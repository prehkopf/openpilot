"""Linux PC bench adapter for a durable exchange at one private app path."""

import ctypes
import os
import re
import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TypeVar

from bench import BenchError, BenchSelector, BootAttempt, Bundle


DIRECTORY_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
RENAME_EXCHANGE = 2
MAX_SAMPLE_AGE_S = 2.0  # Bench fixture staleness window.
MOUNTINFO = Path("/proc/self/mountinfo")
JOURNAL_HEADROOM_BYTES = 256 * 1024
JOURNAL_HEADROOM_INODES = 16
CheckResult = TypeVar("CheckResult")


@dataclass(frozen=True)
class HandoffStatus:
  parked: bool
  runtime_stopped: bool
  observed_at: float


def _exchange(active: Path, replacement: Path) -> None:
  libc = ctypes.CDLL(None, use_errno=True)
  try:
    renameat2 = libc.renameat2
  except AttributeError as exc:
    raise BenchError("atomic directory exchange is unavailable") from exc
  renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
  renameat2.restype = ctypes.c_int

  old_directory = os.open(active.parent, DIRECTORY_FLAGS)
  try:
    new_directory = os.open(replacement.parent, DIRECTORY_FLAGS)
    try:
      if renameat2(old_directory, os.fsencode(active.name), new_directory, os.fsencode(replacement.name), RENAME_EXCHANGE) != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno), str(active))
      os.fsync(old_directory)
      os.fsync(new_directory)
    finally:
      os.close(new_directory)
  finally:
    os.close(old_directory)


def _sync_directory(path: Path) -> None:
  handle = os.open(path, DIRECTORY_FLAGS)
  try:
    os.fsync(handle)
  finally:
    os.close(handle)


def _prepare_copy(bundle: Bundle, target: Path) -> None:
  shutil.copytree(bundle.root, target, symlinks=True)
  replace(bundle, root=target).verify()
  for directory, _, files in os.walk(target, topdown=False):
    for name in files:
      path = Path(directory) / name
      if not path.is_symlink():
        with path.open("rb") as stream:
          os.fsync(stream.fileno())
    _sync_directory(Path(directory))
  _sync_directory(target.parent)


def _require_capacity(root: Path, *copies: Bundle) -> None:
  capacity = os.statvfs(root)
  block = capacity.f_frsize or capacity.f_bsize
  need_bytes = JOURNAL_HEADROOM_BYTES
  need_inodes = JOURNAL_HEADROOM_INODES
  for bundle in copies:
    files = [Path(name) for name in bundle.files]
    links = [Path(name) for name in bundle.links]
    directories = {folder for name in files + links for folder in name.parents}
    entries = len(files) + len(links) + len(directories) + 1
    need_inodes += entries
    # Budget dense copies plus filesystem metadata, even for sparse sources.
    need_bytes += entries * block
    for name in files:
      size = (bundle.root / name).stat().st_size
      need_bytes += ((size + block - 1) // block) * block
    for target in bundle.links.values():
      need_bytes += ((len(os.fsencode(target)) + block - 1) // block) * block
  free_bytes = capacity.f_bavail * block
  if free_bytes < need_bytes:
    raise BenchError(f"insufficient scratch space: need {need_bytes} bytes, have {free_bytes}")
  if capacity.f_files and capacity.f_favail < need_inodes:
    raise BenchError(f"insufficient scratch inodes: need {need_inodes}, have {capacity.f_favail}")


def _require_unmounted_scratch(root: Path) -> None:
  """Reject a leftover updater mount or any other mount in the handoff tree."""
  try:
    mount_table = MOUNTINFO.read_bytes()
  except OSError as exc:
    raise BenchError("cannot read the handoff mount table") from exc
  if not mount_table:
    raise BenchError("empty handoff mount table")
  for row in mount_table.removesuffix(b"\n").split(b"\n"):
    fields, separator, _ = row.partition(b" - ")
    columns = fields.split(b" ")
    if not separator or len(columns) < 6 or not columns[4].startswith(b"/"):
      raise BenchError("invalid handoff mount table")
    path = re.sub(rb"\\(011|012|040|134)", lambda escape: bytes([int(escape[1], 8)]), columns[4])
    if Path(os.fsdecode(path)).is_relative_to(root):
      raise BenchError("a mount remains in the handoff tree")


@contextmanager
def _hold_lock(path: Path) -> Iterator[int]:
  import fcntl

  handle = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
  try:
    try:
      fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
      raise BenchError(f"busy lock: {path.name}") from exc
    yield handle
  finally:
    # A leased child may retain the same open file description after supervisor exit.
    os.close(handle)


class DirectoryHandoff:
  """Exchange verified application copies in a private, single-owner scratch tree."""

  def __init__(self, root: Path, baseline: str, bundles: dict[str, Bundle], status: Callable[[], HandoffStatus | None], *,
               platform_guard: Callable[[], None] | None = None):
    if sys.platform != "linux" or Path("/AGNOS").exists():
      raise BenchError("directory handoff is for an off-device Linux bench")
    self.root = root.resolve()
    if not self.root.name.startswith("rp75-handoff-") or root.is_symlink() or self.root.stat().st_mode & 0o077:
      raise BenchError("handoff requires a private scratch directory from create()")
    self.active = self.root / "active"
    self.rollback = self.root / "rollback"
    self.updater_lock = self.root / "updater.lock"
    self.runtime_lock = self.root / "runtime.lock"
    self.overlay_flag = self.root / "finalized" / ".overlay_consistent"
    self.status = status
    self.platform_guard = platform_guard
    self.bundles = {name: Bundle(bundle.root.resolve(), bundle.revision, dict(bundle.files), dict(bundle.links))
                    for name, bundle in bundles.items()}
    for name, bundle in self.bundles.items():
      if bundles[name].root.is_symlink() or bundle.root.is_relative_to(self.root) or self.root.is_relative_to(bundle.root):
        raise BenchError(f"sealed bundle must be outside the handoff scratch directory: {name}")
    self.selector = BenchSelector(self.root, baseline, self.bundles, platform_guard_required=platform_guard is not None)

  @classmethod
  def create(cls, parent: Path, baseline: str, bundles: dict[str, Bundle], status: Callable[[], HandoffStatus | None], *,
             platform_guard: Callable[[], None] | None = None) -> "DirectoryHandoff":
    if sys.platform != "linux" or Path("/AGNOS").exists():
      raise BenchError("directory handoff is for an off-device Linux bench")
    root = Path(tempfile.mkdtemp(prefix="rp75-handoff-", dir=parent))
    bench = cls(root, baseline, bundles, status, platform_guard=platform_guard)
    protected = bench.bundles[baseline]
    protected.verify()
    _require_capacity(root, protected, protected)
    _prepare_copy(protected, bench.active)
    _prepare_copy(protected, bench.rollback)
    bench.selector.choose(baseline)
    _sync_directory(root.parent)
    return bench

  @contextmanager
  def _locked(self) -> Iterator[int]:
    with _hold_lock(self.root / "handoff.lock"), _hold_lock(self.updater_lock), _hold_lock(self.runtime_lock) as lease:
      if not self.selector.state.is_file() or self.selector.state.is_symlink():
        raise BenchError("missing or invalid handoff journal")
      if not self.active.is_dir() or self.active.is_symlink():
        raise BenchError("missing or invalid active application directory")
      yield lease

  def _require_safe(self, *, require_stopped: bool) -> None:
    sample = self.status()
    if sample is None or sample.parked is not True or not 0 <= time.monotonic() - sample.observed_at <= MAX_SAMPLE_AGE_S:
      raise BenchError("fresh positive parked evidence is required")
    if require_stopped and sample.runtime_stopped is not True:
      raise BenchError("prior runtime must be stopped before exchange")
    if os.path.lexists(self.overlay_flag):
      raise BenchError("a finalized update is staged")
    _require_unmounted_scratch(self.root)
    if self.platform_guard is not None:
      self.platform_guard()

  def choose(self, build: str) -> None:
    with self._locked():
      self._choose(build)

  def _choose(self, build: str) -> None:
    self._require_safe(require_stopped=True)
    if self.selector._read().attempt is not None:
      raise BenchError("resolve the pending handoff before choosing another build")
    if build not in self.bundles:
      raise BenchError(f"unknown build: {build}")
    if build != self.selector.baseline:
      self._arm_rollback(self.bundles[build])
    self.selector.choose(build)

  def begin_boot(self) -> BootAttempt:
    with self._locked():
      return self._begin_boot()

  def _begin_boot(self) -> BootAttempt:
    self._require_safe(require_stopped=True)
    _require_capacity(self.root)
    # Persist the attempt before exchanging the active path. An unconfirmed
    # trial uses the protected copy even if there is no room to stage an app.
    attempt = self.selector.begin_boot()
    if attempt.build == self.selector.baseline:
      self._restore_baseline()
    else:
      bundle = self.bundles[attempt.build]
      self._arm_rollback(bundle)
      self._stage_active(bundle)
    return attempt

  def _matches_baseline(self, path: Path) -> bool:
    baseline = self.bundles[self.selector.baseline]
    try:
      replace(baseline, root=path).verify()
    except BenchError:
      return False
    return True

  def _arm_rollback(self, candidate: Bundle) -> None:
    if self._matches_baseline(self.rollback):
      _require_capacity(self.root, candidate)
      return
    if self.rollback.is_symlink() or (self.rollback.exists() and not self.rollback.is_dir()):
      raise BenchError("invalid rollback directory")
    baseline = self.bundles[self.selector.baseline]
    _require_capacity(self.root, candidate, baseline)
    with tempfile.TemporaryDirectory(prefix="rearm-", dir=self.root) as temporary:
      reserve = Path(temporary) / "app"
      _prepare_copy(baseline, reserve)
      self._require_safe(require_stopped=True)
      _require_capacity(self.root)
      if self.rollback.exists():
        _exchange(self.rollback, reserve)
      else:
        reserve.rename(self.rollback)
        _sync_directory(reserve.parent)
        _sync_directory(self.root)

  def _restore_baseline(self) -> None:
    self._require_safe(require_stopped=True)
    if self._matches_baseline(self.active):
      return
    if self._matches_baseline(self.rollback):
      self._require_safe(require_stopped=True)
      _require_capacity(self.root)
      _exchange(self.active, self.rollback)
      self._require_safe(require_stopped=True)
      return
    # Older bench sessions may have no reserved copy. Retain sealed-source
    # recovery in that case when there is still room to stage it.
    baseline = self.bundles[self.selector.baseline]
    _require_capacity(self.root, baseline)
    self._stage_active(baseline)

  def _stage_active(self, bundle: Bundle) -> None:
    with tempfile.TemporaryDirectory(prefix="exchange-", dir=self.root) as temporary:
      replacement = Path(temporary) / "app"
      _prepare_copy(bundle, replacement)
      self._require_safe(require_stopped=True)
      _require_capacity(self.root)
      _exchange(self.active, replacement)
      self._require_safe(require_stopped=True)

  def confirm_boot(self, attempt: BootAttempt) -> None:
    with self._locked():
      self._confirm_boot(attempt)

  def _confirm_boot(self, attempt: BootAttempt) -> None:
    self._require_safe(require_stopped=False)
    current = self.selector._read()
    if current.attempt is None or attempt != BootAttempt(current.build, self.bundles[current.build].revision, current.attempt):
      raise BenchError("stale or mismatched boot acknowledgement")
    active = self.bundles[current.build]
    replace(active, root=self.active).verify()
    self._require_safe(require_stopped=False)
    self.selector.confirm_boot(attempt)

  def check_boot(self, check: Callable[[BootAttempt, int], CheckResult], *, build: str | None = None) -> tuple[BootAttempt, CheckResult]:
    """Keep the transition locked while a synchronous checker owns the runtime lease."""
    with self._locked() as lease:
      if build is not None:
        self._choose(build)
      attempt = self._begin_boot()
      self._require_safe(require_stopped=True)
      result = check(attempt, lease)
      self._confirm_boot(attempt)
      return attempt, result
