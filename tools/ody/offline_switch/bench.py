"""Filesystem model of offline build selection for PC QA.

This model hands a verified local build identity to a test runner. It has no
device launcher, update integration, process management, or firmware access.
The bench runner must be the sole writer to its temporary state directory.
"""

import hashlib
import json
import os
import re
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path


AGNOS_MANIFEST = "platform/agnos.json"
PANDA_APP = "platform/panda_h7.bin.signed"
PANDA_BOOTSTUB = "platform/bootstub.panda_h7.bin"


class BenchError(ValueError):
  pass


@dataclass(frozen=True)
class Bundle:
  root: Path
  revision: str
  files: dict[str, str]
  links: dict[str, str] = field(default_factory=dict)

  def _verify_link(self, path: Path, relative: str, root: Path) -> None:
    target = os.readlink(path)
    target_path = Path(target)
    if self.links.get(relative) != target or target_path.is_absolute():
      raise BenchError(f"unexpected symlink in bundle: {relative}")
    depth = len(Path(relative).parent.parts)
    for component in target_path.parts:
      depth += -1 if component == ".." else 1
      if depth < 0:
        raise BenchError(f"symlink leaves bundle: {relative}")
    try:
      destination = path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
      raise BenchError(f"unresolvable bundle symlink: {relative}") from exc
    if not destination.is_relative_to(root):
      raise BenchError(f"symlink leaves bundle: {relative}")

  def verify(self) -> None:
    if re.fullmatch(r"[0-9a-f]{40}", self.revision) is None:
      raise BenchError("a full application commit is required")
    if self.root.is_symlink() or not self.root.is_dir():
      raise BenchError("bundle must be a local directory")
    if not {AGNOS_MANIFEST, PANDA_APP, PANDA_BOOTSTUB} <= self.files.keys():
      raise BenchError("bundle does not account for all platform files")
    if self.files.keys() & self.links.keys():
      raise BenchError("bundle entry is both a file and a symlink")

    root = self.root.resolve()
    found = set()
    for path in self.root.rglob("*"):
      relative = path.relative_to(self.root).as_posix()
      if path.is_symlink():
        self._verify_link(path, relative, root)
      elif path.is_dir():
        continue
      else:
        if relative not in self.files or not path.is_file():
          raise BenchError(f"unexpected bundle entry: {relative}")
        with path.open("rb") as stream:
          if hashlib.file_digest(stream, "sha256").hexdigest() != self.files[relative]:
            raise BenchError(f"bundle digest mismatch: {relative}")
      found.add(relative)
    expected = self.files.keys() | self.links.keys()
    if found != expected:
      raise BenchError(f"missing bundle files: {sorted(expected - found)}")


@dataclass(frozen=True)
class BootAttempt:
  build: str
  revision: str
  token: str


@dataclass(frozen=True)
class _Selection:
  build: str
  attempt: str | None = None


class BenchSelector:
  def __init__(self, state_dir: Path, baseline: str, bundles: dict[str, Bundle], *, platform_guard_required: bool = False):
    self.state = state_dir / "selection.json"
    self.baseline = baseline
    self.bundles = bundles.copy()
    # A fresh controller must opt into the same guard even while recovering an unconfirmed attempt.
    self.journal_version = 2 if platform_guard_required else 1
    if baseline not in self.bundles:
      raise BenchError("baseline bundle is required")

  def choose(self, build: str) -> None:
    self._read()  # Preserve an unreadable state for inspection.
    self._verify(self.baseline)
    if build != self.baseline:
      self._verify(build)
    self._write(_Selection(build))

  def begin_boot(self) -> BootAttempt:
    previous = self._read()
    baseline = self._verify(self.baseline)
    chosen = self.baseline if previous.attempt else previous.build
    bundle = baseline
    if chosen != self.baseline:
      try:
        bundle = self._verify(chosen)
      except BenchError:
        chosen = self.baseline

    # Persist the attempt before consuming the build. A missing acknowledgement
    # on the next invocation sends the runner back to the baseline.
    token = uuid.uuid4().hex
    self._write(_Selection(chosen, token))
    return BootAttempt(chosen, bundle.revision, token)

  def confirm_boot(self, attempt: BootAttempt) -> None:
    current = self._read()
    if current.attempt is None or attempt != BootAttempt(current.build, self.bundles[current.build].revision, current.attempt):
      raise BenchError("stale or mismatched boot acknowledgement")
    self._write(_Selection(current.build))

  def _verify(self, build: str) -> Bundle:
    if build not in self.bundles:
      raise BenchError(f"unknown build: {build}")
    baseline = self.bundles[self.baseline]
    bundle = self.bundles[build]
    for artifact in (AGNOS_MANIFEST, PANDA_APP, PANDA_BOOTSTUB):
      if bundle.files.get(artifact) != baseline.files.get(artifact):
        raise BenchError(f"platform differs from baseline: {artifact}")
    bundle.verify()
    return bundle

  def _read(self) -> _Selection:
    try:
      data = json.loads(self.state.read_text(encoding="utf-8"))
    except FileNotFoundError:
      return _Selection(self.baseline)
    except (UnicodeError, json.JSONDecodeError) as exc:
      raise BenchError("selector state is unreadable") from exc
    if not isinstance(data, dict) or data.keys() != {"version", "baseline", "build", "attempt"}:
      raise BenchError("selector state schema is invalid")
    if type(data["version"]) is not int or data["version"] not in (1, 2) or data["baseline"] != self.baseline:
      raise BenchError("selector state baseline or version differs")
    if data["version"] != self.journal_version:
      raise BenchError("selector platform guard does not match the journal")
    if not isinstance(data["build"], str) or data["build"] not in self.bundles:
      raise BenchError("selector state names an unknown build")
    token = data["attempt"]
    if token is not None and (not isinstance(token, str) or re.fullmatch(r"[0-9a-f]{32}", token) is None):
      raise BenchError("selector state attempt is invalid")
    return _Selection(data["build"], token)

  def _write(self, selection: _Selection) -> None:
    stream = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.state.parent, delete=False)
    temporary = Path(stream.name)
    try:
      with stream:
        json.dump({"version": self.journal_version, "baseline": self.baseline, **asdict(selection)}, stream)
        stream.flush()
        os.fsync(stream.fileno())
      os.replace(temporary, self.state)
      if os.name == "posix":
        directory = os.open(self.state.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
          os.fsync(directory)
        finally:
          os.close(directory)
    finally:
      temporary.unlink(missing_ok=True)
