"""Run the three exact stock launchers against disposable, offline staging trees."""

import argparse
import hashlib
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory

from app_exchange import _hold_lock
from bench import BenchError
from run_source_bench import REVISIONS
from source_inventory import InventoryError, verify_checkout
from updater_bench import _require_bench


ENV = {"LC_ALL": "C", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
LAUNCH_FILES = ("launch_openpilot.sh", "launch_chffrplus.sh", "launch_env.sh")
DATA = Path("data")
APP = DATA / "openpilot"
STAGING = DATA / "safe_staging"
FINALIZED = STAGING / "finalized"
MARKER = FINALIZED / ".overlay_consistent"
BACKUP = STAGING / "old_openpilot"
UPDATER_LOCK = Path("tmp/safe_staging_overlay.lock")
LAUNCHER_LOCK = Path("tmp/rp75-launcher.lock")
FIXTURE_USER = 65534
MANAGER = "openpilot/system/manager/manager.py"
MANAGER_FIXTURE = """#!/bin/bash
read -r revision < /data/openpilot/rp75-fixture-identity
printf 'RP75_MANAGER %s %s %s\n' "$revision" "$PYTHONPATH" "$PWD"
kill -TERM "$PPID"
"""
MANAGER_LIFETIME_FIXTURE = """#!/bin/bash
read -r revision < /data/openpilot/rp75-fixture-identity
printf 'RP75_LIFETIME %s %s %s %s %s\n' "$revision" "$PYTHONPATH" "$PWD" "$$" "$PPID"
read -r release && [ "$release" = exit ]
"""
MV_CUT = """#!/bin/bash
/bin/mv.real "$@" || exit "$?"
if [ "$1" = /data/openpilot ] && [ "$2" = /data/safe_staging/old_openpilot ]; then
  printf '%s\n' RP75_CUT_AFTER_FIRST_MOVE
  kill -KILL "$PPID"
fi
"""


def _require(condition: bool, message: str) -> None:
  if not condition:
    raise BenchError(message)


def _executable(path: Path, contents: bytes) -> None:
  path.write_bytes(contents)
  path.chmod(0o755)


def _stage_tools(jail: Path) -> None:
  commands = ("bash", "dirname", "env", "find", "grep", "ln", "mv", "rm", "sleep")
  (jail / "usr/bin").mkdir(parents=True)
  (jail / "bin").symlink_to("usr/bin")
  dependencies = set()
  for command in commands:
    binary = shutil.which(command, path=ENV["PATH"])
    _require(binary is not None, f"missing bench tool: {command}")
    shutil.copy2(binary, jail / "usr/bin" / command)
    output = subprocess.check_output(["ldd", binary], env=ENV, text=True)
    _require("not found" not in output, f"unresolved bench tool dependencies: {command}")
    dependencies.update(re.findall(r"(?:=>\s+|^\s*)(/\S+)\s+\(0x", output, re.M))
  for dependency in sorted(dependencies):
    target = jail / dependency.removeprefix("/")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(dependency, target)
  _executable(jail / "usr/bin/tmux", b"#!/bin/bash\nexit 0\n")
  (jail / "dev").mkdir()
  (jail / "dev/null").touch(mode=0o666)
  (jail / "dev/null").chmod(0o666)


def _populate_app(target: Path, sources: dict[str, bytes], revision: str, *, overlay: bool = False) -> None:
  target.mkdir(parents=True)
  for name, source in sources.items():
    _executable(target / name, source)
  (target / ".git").mkdir()
  (target / "prebuilt").touch()
  (target / "rp75-fixture-identity").write_text(revision + "\n")
  (target / Path(MANAGER).parent).mkdir(parents=True)
  _executable(target / MANAGER, MANAGER_FIXTURE.encode())
  # Keep the legacy AGNOS transition out of this app-only fixture.
  (target / "system/hardware/tici").mkdir(parents=True)
  (target / "system/hardware/tici/agnos.json").symlink_to("unused-in-app-fixture")
  if overlay:
    marker = target / ".overlay_init"
    marker.touch()
    os.utime(target / ".git", (1, 1))
    os.utime(marker, (2, 2))


def _identity(app: Path) -> str:
  return (app / "rp75-fixture-identity").read_text().strip()


def _stock_command(jail: Path) -> list[str]:
  return ["chroot", f"--userspec={FIXTURE_USER}:{FIXTURE_USER}", "--groups=", str(jail), "/bin/bash", "-c",
          "cd /data/openpilot && exec /bin/bash /data/openpilot/launch_openpilot.sh"]


def _run_stock(jail: Path) -> subprocess.CompletedProcess:
  return subprocess.run(_stock_command(jail), env=ENV, capture_output=True, text=True, check=False, timeout=10, cwd=jail.parent)


def _observe_manager(result: subprocess.CompletedProcess, expected: str) -> None:
  receipt = [line for line in result.stdout.splitlines() if line.startswith("RP75_MANAGER ")]
  _require(result.returncode == -signal.SIGTERM and receipt == [f"RP75_MANAGER {expected} /data/openpilot /data/openpilot/openpilot/system/manager"],
           f"unexpected fixture manager result ({result.returncode}): {result.stdout[-512:]} {result.stderr[-512:]}")


@contextmanager
def _guarded_lease(jail: Path, expected: str) -> Iterator[int]:
  with _hold_lock(jail / LAUNCHER_LOCK) as lease, _hold_lock(jail / UPDATER_LOCK):
    if any(os.path.lexists(jail / name) for name in (MARKER, BACKUP)):
      raise BenchError("the stock launcher has unresolved update staging")
    _require((jail / APP).is_dir() and _identity(jail / APP) == expected, "the selected fixture app is unavailable")
    yield lease


def _guarded_start(jail: Path, expected: str) -> None:
  with _guarded_lease(jail, expected):
    _observe_manager(_run_stock(jail), expected)
    _require(_identity(jail / APP) == expected, "stock launch replaced the selected app")


def _expect_refusal(jail: Path, expected: str, reason: str) -> None:
  try:
    _guarded_start(jail, expected)
  except BenchError as exc:
    if reason not in str(exc):
      raise
  else:
    raise BenchError(f"guarded launch accepted {reason}")


def _scenario(parent: Path, sources: dict[str, bytes], revision: str, *, finalized: bool = False, cut: bool = False) -> Path:
  jail = parent / "jail"
  jail.mkdir()
  _stage_tools(jail)
  (jail / "tmp").mkdir()
  (jail / STAGING).mkdir(parents=True)
  _populate_app(jail / APP, sources, revision, overlay=True)
  if finalized:
    _populate_app(jail / FINALIZED, sources, "finalized-fixture")
    (jail / MARKER).touch()
  if cut:
    mv = jail / "usr/bin/mv"
    mv.rename(mv.with_name("mv.real"))
    _executable(mv, MV_CUT.encode())
  for location in (jail / DATA, *sorted((jail / DATA).rglob("*")), jail / "tmp"):
    os.chown(location, FIXTURE_USER, FIXTURE_USER, follow_symlinks=False)
  return jail


def _lease_owner(jail: Path, revision: str) -> None:
  _require(jail.name == "jail" and jail.resolve() == jail and jail.parent.parent.name.startswith("rp75-stock-launch-")
           and jail.parent.stat().st_mode & 0o077 == 0 and revision in REVISIONS.values(), "expected a private exact launcher fixture")
  with _guarded_lease(jail, revision) as lease:
    # Keep the launcher lease live in the stock shell after the owner exits.
    result = subprocess.run(_stock_command(jail), env=ENV, cwd=jail.parent, pass_fds=(lease,), check=False)
    _require(result.returncode == 0, "the owned launcher exited")


def _check_lifetime(jail: Path, revision: str) -> dict:
  _executable(jail / APP / MANAGER, MANAGER_LIFETIME_FIXTURE.encode())
  command = [sys.executable, "-B", str(Path(__file__).resolve()), "--lease-owner", str(jail), revision]
  with subprocess.Popen(command, env=ENV, cwd=jail.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        start_new_session=True) as owner:
    manager_fd = launcher_fd = None
    try:
      _require(bool(select.select([owner.stdout], [], [], 10)[0]), "owned launcher did not reach the manager")
      receipt = os.read(owner.stdout.fileno(), 512).split()
      prefix = [b"RP75_LIFETIME", revision.encode(), b"/data/openpilot", b"/data/openpilot/openpilot/system/manager"]
      _require(len(receipt) == 6 and receipt[:4] == prefix and all(part.isdigit() for part in receipt[4:]),
               "owned launcher manager receipt is missing or incorrect")
      manager, launcher = map(int, receipt[4:])
      _require(all(os.getpgid(pid) == owner.pid for pid in (manager, launcher)), "launcher or manager escaped the owned group")
      _require(os.readlink(jail / DATA / "pythonpath") == "/data/openpilot", "launcher published the wrong app path")
      manager_fd = os.pidfd_open(manager)
      launcher_fd = os.pidfd_open(launcher)

      owner.kill()
      _require(owner.wait(timeout=10) == -signal.SIGKILL, "launcher owner death was not observed")
      with _hold_lock(jail / UPDATER_LOCK):
        _expect_refusal(jail, revision, f"busy lock: {LAUNCHER_LOCK.name}")
      _require(not select.select([manager_fd, launcher_fd], [], [], 0)[0], "an owned process exited with its supervisor")

      owner.stdin.write(b"exit\n")
      owner.stdin.flush()
      _require(bool(select.select([manager_fd], [], [], 10)[0]), "fixture manager did not exit")
      _require(not select.select([launcher_fd], [], [], 0)[0], "stock launcher exited with the fixture manager")
      with _hold_lock(jail / UPDATER_LOCK):
        _expect_refusal(jail, revision, f"busy lock: {LAUNCHER_LOCK.name}")
    finally:
      with suppress(ProcessLookupError):
        os.killpg(owner.pid, signal.SIGKILL)
      for handle in (manager_fd, launcher_fd):
        if handle is not None:
          os.close(handle)

  deadline = time.monotonic() + 5
  while True:
    try:
      with _guarded_lease(jail, revision):
        _executable(jail / APP / MANAGER, MANAGER_FIXTURE.encode())
        _observe_manager(_run_stock(jail), revision)
      break
    except BenchError as exc:
      if str(exc) != f"busy lock: {LAUNCHER_LOCK.name}" or time.monotonic() >= deadline:
        raise
      time.sleep(0.02)

  return {"owner_death_preserved_launcher_lease": True, "manager_exit_left_launcher_live_and_leased": True,
          "competing_guarded_start_refused_until_group_stopped": True, "fresh_guarded_launch_verified": True}


def _exercise(parent: Path, checkout: Path, revision: str) -> dict:
  verify_checkout(checkout, revision)
  sources = {name: subprocess.check_output(["git", "show", f"{revision}:{name}"], cwd=checkout, env=ENV) for name in LAUNCH_FILES}
  with TemporaryDirectory(dir=parent) as scratch:
    jail = _scenario(Path(scratch), sources, revision)
    for lock in (UPDATER_LOCK, LAUNCHER_LOCK):
      with _hold_lock(jail / lock):
        _expect_refusal(jail, revision, "busy lock")
    _guarded_start(jail, revision)
  with TemporaryDirectory(dir=parent) as scratch:
    jail = _scenario(Path(scratch), sources, revision, finalized=True)
    _expect_refusal(jail, revision, "unresolved update staging")
    _require(_identity(jail / APP) == revision and (jail / MARKER).is_file(), "refusal changed the staged or active app")
    with _hold_lock(jail / UPDATER_LOCK):
      _observe_manager(_run_stock(jail), "finalized-fixture")
    _require(_identity(jail / BACKUP) == revision and _identity(jail / APP) == "finalized-fixture", "stock update did not move both apps")
  with TemporaryDirectory(dir=parent) as scratch:
    jail = _scenario(Path(scratch), sources, revision, finalized=True, cut=True)
    with _hold_lock(jail / UPDATER_LOCK):
      stopped = _run_stock(jail)
    _require(stopped.returncode == -signal.SIGKILL and "RP75_CUT_AFTER_FIRST_MOVE" in stopped.stdout, "stock update cut was missed")
    _require(not os.path.lexists(jail / APP) and _identity(jail / BACKUP) == revision and (jail / MARKER).is_file(),
             "stock update cut did not preserve the expected backup and finalized update")
    _expect_refusal(jail, revision, "unresolved update staging")
  with TemporaryDirectory(dir=parent) as scratch:
    lifetime = _check_lifetime(_scenario(Path(scratch), sources, revision), revision)
  return {"revision": revision, "scripts_sha256": {name: hashlib.sha256(data).hexdigest() for name, data in sources.items()},
          "guarded_clean_launch": True, "held_leases_and_finalized_stage_refused": True,
          "stock_can_install_with_updater_lock_held": True, "stock_cut_leaves_active_path_missing": True, "interrupted_stage_refused": True,
          "launcher_process_lifetime": lifetime}


def main() -> None:
  if sys.argv[1:2] == ["--lease-owner"]:
    _require_bench()
    _, _, jail, revision = sys.argv
    _lease_owner(Path(jail), revision)
    return
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("checkouts", type=Path, help="root containing the three exact hydrated worktrees")
  args = parser.parse_args()
  try:
    _require_bench()
    with TemporaryDirectory(prefix="rp75-stock-launch-") as scratch:
      builds = {name: _exercise(Path(scratch), args.checkouts.resolve() / name, revision) for name, revision in REVISIONS.items()}
    print(json.dumps({"scope": "exact stock launcher scripts in isolated app-only staging fixtures", "builds": builds}, indent=2, sort_keys=True))
  except (BenchError, InventoryError, OSError, subprocess.SubprocessError) as exc:
    parser.exit(1, f"RP-75 launcher bench failed: {exc}\n")


if __name__ == "__main__":
  main()
