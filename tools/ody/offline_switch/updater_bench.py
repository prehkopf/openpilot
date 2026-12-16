"""Verify that each pinned stock updater starts after an isolated handoff."""

import argparse
import hashlib
import json
import os
import select
import signal
import socket
import stat
import subprocess
import sys
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

from app_exchange import _hold_lock
from bench import BenchError
from run_source_bench import REVISIONS
from settings_native import scratch_store
from source_inventory import InventoryError, verify_checkout


UPDATED = Path("openpilot/system/updated/updated.py")
ORIGIN = "https://github.com/prehkopf/openpilot.git"
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
       "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1", "GIT_LFS_SKIP_SMUDGE": "1", "GIT_OPTIONAL_LOCKS": "0", "GIT_ALLOW_PROTOCOL": ""}


class DestinationRefused(BenchError):
  """The owned updater must stay stopped with these settings or Git configuration."""


def _require(condition: bool, message: str) -> None:
  if not condition:
    raise BenchError(message)


def _require_bench() -> None:
  _require(sys.platform == "linux" and os.geteuid() == 0 and not Path("/AGNOS").exists(), "this bench requires off-device Linux mount privileges")
  _require({name for _, name in socket.if_nameindex()} <= {"lo"}, "run in an isolated network namespace")
  _require(Path("/proc/self/ns/mnt").readlink() != Path("/proc/1/ns/mnt").readlink(), "run in a private mount namespace")


def _git(cwd: Path, *args: str, local_clone: bool = False) -> str:
  env = dict(ENV, GIT_ALLOW_PROTOCOL="file") if local_clone else ENV
  try:
    return subprocess.check_output(["git", *args], cwd=cwd, env=env, stderr=subprocess.STDOUT, text=True, timeout=45).strip()
  except subprocess.CalledProcessError as exc:
    raise BenchError(f"scratch git {args[0]} failed: {exc.output.strip()}") from exc


def _setting_bytes(directory: int, key: str) -> bytes | None:
  try:
    fd = os.open(key, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
  except FileNotFoundError:
    return None
  except OSError as exc:
    raise DestinationRefused(f"cannot read {key} from the selected settings store") from exc
  with os.fdopen(fd, "rb") as stream:
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
      raise DestinationRefused(f"invalid {key} in the selected settings store")
    return stream.read(4097)


def verify_update_destination(active: Path, build: str, revision: str) -> None:
  _require_bench()
  store = scratch_store(active, build)
  if REVISIONS.get(build) != revision or _git(active, "rev-parse", "HEAD") != revision or _git(active, "branch", "--show-current") != build:
    raise DestinationRefused("the checked-out build differs from the selected updater pin")
  origin = ORIGIN.encode()
  origins = [(("config", "--local", "--null", "--get-all", "remote.origin.url"), origin + b"\0"),
             (("remote", "get-url", "--all", "origin"), origin + b"\n")]
  for command, expected in origins:
    result = subprocess.run(["git", *command], cwd=active, env=ENV, capture_output=True, check=False, timeout=15)
    if result.returncode or result.stdout != expected:
      raise DestinationRefused("the configured or effective Git origin differs from the selected updater origin")

  identity = store.identity()
  directory = os.open(store.visible, os.O_RDONLY | os.O_DIRECTORY)
  try:
    info = os.fstat(directory)
    if (info.st_dev, info.st_ino) != identity:
      raise DestinationRefused("the settings directory changed before updater admission")
    for key, permitted in {"UpdaterTargetBranch": (None, build.encode()), "UpdaterTargetRemote": (None, b"", origin),
                           "DisableUpdates": (None, b"0")}.items():
      if _setting_bytes(directory, key) not in permitted:
        raise DestinationRefused(f"{key} prevents updater admission for the selected build")
    if store.identity() != identity:
      raise DestinationRefused("the settings directory changed during updater admission")
  finally:
    os.close(directory)


def _stage_checkout(root: Path, checkout: Path, build: str, revision: str) -> None:
  app = root / "active"
  _git(root, "clone", "--quiet", "--shared", "--no-checkout", str(checkout), str(app), local_clone=True)
  _git(app, "sparse-checkout", "set", "--no-cone", "/CHANGELOG.md", "/openpilot/sunnypilot/common/version.h")
  _git(app, "checkout", "--quiet", "--no-track", "-B", build, revision)
  _git(app, "remote", "set-url", "origin", ORIGIN)
  _require(_git(app, "rev-parse", "HEAD") == revision and _git(app, "branch", "--show-current") == build, "scratch checkout identity changed")


def _read_report(reader: int, logs=None) -> dict:
  if select.select([reader], [], [], 45)[0]:
    data = os.read(reader, 4096)
    if data:
      return json.loads(data)
  if logs is not None:
    logs.seek(0)
    raise BenchError(f"updater did not produce a receipt\n{logs.read(8192).decode(errors='replace')}")
  raise BenchError("updater did not produce a receipt")


def _updater_paths(root: Path) -> tuple[Path, Path, Path]:
  owner = root
  if root.name.startswith("rp75-updater-run-"):
    owner = root.parent
    _require(owner.name.startswith("rp75-handoff-") and owner.stat().st_mode & 0o077 == 0, "expected the private handoff owner")
  return owner / "active", root / "staging", owner / "updater.lock"


def _params_environment(root: Path, checkout: Path, build: str) -> dict[str, str]:
  shared = root.name.startswith("rp75-updater-run-") or (
    root.name.startswith("rp75-updater-portable-") and root.parent.name.startswith("rp75-real-app-"))
  if shared:
    active, _, _ = _updater_paths(root)
    _require(checkout == active, "shared synthetic settings require the selected scratch runtime")
    store = scratch_store(checkout, build)
    store.identity()
    return store.environment()
  return {"PARAMS_ROOT": str(root / "settings"), "OPENPILOT_PREFIX": root.name}


def _bench_environment(root: Path, checkout: Path, build: str) -> dict[str, str]:
  _, stage, lock = _updater_paths(root)
  return dict(ENV, PYTHONPATH=os.pathsep.join(str(checkout / name) for name in (".", "opendbc_repo", "msgq_repo")),
              UPDATER_LOCK_FILE=str(lock), UPDATER_STAGING_ROOT=str(stage),
              **_params_environment(root, checkout, build))


def _verify_build(root: Path, checkout: Path, build: str, revision: str) -> dict:
  verify_checkout(checkout, revision)
  _stage_checkout(root, checkout, build, revision)
  return _verify_updater(root, checkout, build, revision)


def _verify_updater(root: Path, checkout: Path, build: str, revision: str) -> dict:
  app, stage, lock = _updater_paths(root)
  merged = stage / "merged"
  canary = app / ".overlay_init"
  env = _bench_environment(root, checkout, build)
  argv = [sys.executable, "-B", str(Path(__file__).resolve()), "--child", str(root), str(checkout), build, revision]

  with _hold_lock(lock):
    blocked = subprocess.run([*argv, "-1"], env=env, cwd=root, capture_output=True, text=True, timeout=30, check=False)
    _require(blocked.returncode != 0 and "couldn't get overlay lock" in blocked.stderr and not stage.exists(),
             f"real updater did not reject a held lock\n{blocked.stderr[-4096:]}")

  reader, writer = os.pipe()
  with os.fdopen(reader, "rb", buffering=0), os.fdopen(writer, "wb", buffering=0) as sender, TemporaryFile() as logs:
    child = subprocess.Popen([*argv, str(writer)], env=env, cwd=root, stdin=subprocess.DEVNULL, stdout=logs, stderr=subprocess.STDOUT,
                             pass_fds=(writer,))
    sender.close()
    try:
      ready = _read_report(reader, logs)
      _require(ready == {"phase": "ready", "build": build, "revision": revision, "origin": ORIGIN, "state": "idle", "failures": 0},
               f"unexpected updater startup receipt: {ready}")
      _require(merged.is_mount(), "stock updater did not mount the selected app")
      _require(canary.is_file() and not canary.is_symlink() and canary.stat().st_size == 0,
               "stock updater did not create the expected active-root canary")
      try:
        with _hold_lock(lock):
          raise BenchError("updater did not keep its lock while idle")
      except BenchError as exc:
        if "busy lock" not in str(exc):
          raise

      child.send_signal(signal.SIGUSR1)
      offline = _read_report(reader, logs)
      _require(offline == {**ready, "phase": "offline-check", "failures": 1}, f"unexpected offline updater receipt: {offline}")
      _require(not os.path.lexists(canary), "the failed stock update check left the active-root canary behind")
      _require(not os.path.lexists(stage / "finalized/.overlay_consistent"), "offline updater finalized an app")
      _require(_git(app, "rev-parse", "HEAD") == revision and _git(app, "remote", "get-url", "origin") == ORIGIN,
               "offline updater changed the active selection")
    finally:
      if child.poll() is None:
        child.terminate()
        try:
          child.wait(timeout=10)
        except subprocess.TimeoutExpired:
          child.kill()
          child.wait()
      overlay_survived_exit = merged.is_mount()
      if overlay_survived_exit:
        subprocess.run(["umount", str(merged)], env=ENV, check=True, timeout=15)
  _require(overlay_survived_exit and not merged.is_mount(), "expected a stopped updater to need explicit overlay unmount")
  with _hold_lock(lock):
    _require(not (stage / "finalized/.overlay_consistent").exists(), "stopped updater left a finalized marker")
  return {"revision": revision, "updater_sha256": hashlib.sha256((checkout / UPDATED).read_bytes()).hexdigest(),
          "held_lock_refused": True, "ready_after_release": ready, "offline_check": offline,
          "overlay_survived_process_exit": overlay_survived_exit, "overlay_cleanly_unmounted": True}


def _configure_updater(root: Path, checkout: Path, build: str, revision: str, writer: int):
  _require_bench()
  _require(root.resolve() == root and root.name.startswith("rp75-updater-") and root.stat().st_mode & 0o077 == 0, "expected private updater scratch")
  app, stage, lock = _updater_paths(root)
  _require(all(os.environ.get(name) == value for name, value in _params_environment(root, checkout, build).items())
           and os.environ.get("UPDATER_STAGING_ROOT") == str(stage) and os.environ.get("UPDATER_LOCK_FILE") == str(lock)
           and os.environ.get("GIT_ALLOW_PROTOCOL") == "", "updater environment escaped scratch")
  if root.name.startswith("rp75-updater-run-"):
    verify_update_destination(app, build, revision)

  from openpilot.common import params as params_module
  from openpilot.system.updated import updated

  _require(Path(updated.__file__).resolve() == checkout / UPDATED and not updated.AGNOS, "the wrong updater module was imported")
  _require(Path(params_module.lib._name).resolve() == checkout / "openpilot/common/libparams_c.so",
           "the updater loaded native Params outside the selected checkout")
  _require(updated.STAGING_ROOT == str(stage) and updated.LOCK_FILE == str(lock), "the updater opened paths outside scratch")
  updated.BASEDIR = str(app)
  updated.OVERLAY_INIT = app / ".overlay_init"
  updated.get_build_metadata = partial(updated.get_build_metadata, str(app))
  stock_run = updated.run
  stock_sleep = updated.WaitTimeHelper.sleep
  merged = stage / "merged"
  overlay = f"lowerdir={app},upperdir={stage / 'upper'},workdir={stage / 'metadata'}"

  def scratch_run(command: list[str], cwd: str | None = None) -> str:
    if command[0] != "sudo":
      return stock_run(command, cwd)
    if command == ["sudo", "rm", "-rf", str(stage)] and not os.path.lexists(stage):
      # A fresh fixture already has the expected empty state.
      return ""
    if command in (["sudo", "mount", "-t", "overlay", "-o", overlay, "none", str(merged)],
                   ["sudo", "chmod", "755", str(stage / "metadata/work")]):
      return stock_run(command[1:], cwd)
    raise BenchError("unexpected privileged action from the exact stock updater")

  def observe_then_wait(helper, timeout):
    params = updated.Params()
    source = updated.Updater()
    failures = params.get("UpdateFailedCount")
    description = params.get("UpdaterCurrentDescription")
    _require(merged.is_mount() and isinstance(description, str) and build in description and revision[:7] in description
             and not params.get_bool("UpdateAvailable"), "updater did not report the verified active app")
    if failures == 1:
      _require("transport 'https' not allowed" in (params.get("LastUpdateException") or ""), "the offline transport gate was not reported")
    receipt = {"phase": "ready" if failures == 0 else "offline-check", "build": source.get_branch(str(merged)),
               "revision": source.get_commit_hash(str(merged)), "origin": _git(merged, "remote", "get-url", "origin"),
               "state": params.get("UpdaterState"), "failures": failures}
    os.write(writer, json.dumps(receipt).encode())
    stock_sleep(helper, timeout)

  updated.run = scratch_run
  updated.WaitTimeHelper.sleep = observe_then_wait
  return updated


def _child(root: Path, checkout: Path, build: str, revision: str, writer: int) -> None:
  _configure_updater(root, checkout, build, revision, writer).main()


def main() -> None:
  if sys.argv[1:2] == ["--child"]:
    root, checkout, build, revision, writer = sys.argv[2:]
    _child(Path(root), Path(checkout), build, revision, int(writer))
    return
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("checkouts", type=Path, help="parent of the three verified native x86 worktrees")
  args = parser.parse_args()
  try:
    _require_bench()
    results = {}
    for build, revision in REVISIONS.items():
      with TemporaryDirectory(prefix="rp75-updater-") as scratch:
        results[build] = _verify_build(Path(scratch), args.checkouts.resolve() / build, build, revision)
    print(json.dumps({"scope": "exact stock updater with native Params, disposable OverlayFS, and disabled Git transports", "builds": results},
                     indent=2, sort_keys=True))
  except (BenchError, InventoryError, OSError, subprocess.SubprocessError) as exc:
    parser.exit(1, f"RP-75 stock updater bench failed: {exc}\n")


if __name__ == "__main__":
  main()
