"""Run the three exact stock launchers against disposable, offline staging trees."""

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from app_exchange import _hold_lock
from bench import BenchError
from run_source_bench import REVISIONS
from source_inventory import InventoryError, verify_checkout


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


def _run_stock(jail: Path) -> subprocess.CompletedProcess:
  command = ["chroot", f"--userspec={FIXTURE_USER}:{FIXTURE_USER}", "--groups=", str(jail), "/bin/bash", "-c",
             "cd /data/openpilot && exec /bin/bash /data/openpilot/launch_openpilot.sh"]
  return subprocess.run(command, env=ENV, capture_output=True, text=True, check=False, timeout=10, cwd=jail.parent)


def _observe_manager(result: subprocess.CompletedProcess, expected: str) -> None:
  receipt = [line for line in result.stdout.splitlines() if line.startswith("RP75_MANAGER ")]
  _require(result.returncode == -signal.SIGTERM and receipt == [f"RP75_MANAGER {expected} /data/openpilot /data/openpilot/openpilot/system/manager"],
           f"unexpected fixture manager result ({result.returncode}): {result.stdout[-512:]} {result.stderr[-512:]}")


def _guarded_start(jail: Path, expected: str) -> None:
  # Both leases are held across the fixed-path validation and stock launch.
  with _hold_lock(jail / LAUNCHER_LOCK), _hold_lock(jail / UPDATER_LOCK):
    if any(os.path.lexists(jail / name) for name in (MARKER, BACKUP)):
      raise BenchError("the stock launcher has unresolved update staging")
    _require((jail / APP).is_dir() and _identity(jail / APP) == expected, "the selected fixture app is unavailable")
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
  return {"revision": revision, "scripts_sha256": {name: hashlib.sha256(data).hexdigest() for name, data in sources.items()},
          "guarded_clean_launch": True, "held_leases_and_finalized_stage_refused": True,
          "stock_can_install_with_updater_lock_held": True, "stock_cut_leaves_active_path_missing": True, "interrupted_stage_refused": True}


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("checkouts", type=Path, help="root containing the three exact hydrated worktrees")
  args = parser.parse_args()
  try:
    _require(sys.platform == "linux" and not Path("/AGNOS").exists() and os.geteuid() == 0,
             "run with chroot privileges on an off-device Linux bench")
    _require({name for _, name in socket.if_nameindex()} <= {"lo"}, "run in an isolated network namespace")
    with TemporaryDirectory(prefix="rp75-stock-launch-") as scratch:
      builds = {name: _exercise(Path(scratch), args.checkouts.resolve() / name, revision) for name, revision in REVISIONS.items()}
    print(json.dumps({"scope": "exact stock launcher scripts in isolated app-only staging fixtures", "builds": builds}, indent=2, sort_keys=True))
  except (BenchError, InventoryError, OSError, subprocess.SubprocessError) as exc:
    parser.exit(1, f"RP-75 launcher bench failed: {exc}\n")


if __name__ == "__main__":
  main()
