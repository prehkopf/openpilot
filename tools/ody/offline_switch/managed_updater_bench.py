"""Exercise the exact manager process controls with the stock updater in scratch."""

import argparse
import hashlib
import json
import multiprocessing
import os
import signal
import socket
import subprocess
import sys
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

from app_exchange import _hold_lock
from bench import BenchError
from run_source_bench import REVISIONS
from settings_native import scratch_store
from source_inventory import InventoryError, verify_checkout
from updater_bench import (
  ENV, ORIGIN, UPDATED, _bench_environment, _configure_updater, _git, _read_report, _require, _require_bench, _stage_checkout, _updater_paths,
)


MANAGER_PROCESS = Path("openpilot/system/manager/process.py")
MANAGER_CONFIG = Path("openpilot/system/manager/process_config.py")
RESULT_PREFIX = "RP75_MANAGED_UPDATER "
LEASE_HELD = b"L"
OVERLAY_LEFT_MOUNTED = b"M"
ACKNOWLEDGED = b"+"


def _observe_barrier(channel: socket.socket | None, event: bytes) -> None:
  if channel is not None:
    channel.sendall(event)
    _require(channel.recv(1) == ACKNOWLEDGED, "the exchange owner did not acknowledge the updater state")


def _manager(root: Path, checkout: Path, build: str, revision: str, channel: socket.socket | None = None) -> dict:
  # Use the pinned PythonProcess and its own launcher. Linux fork preserves the
  # scratch updater adapter without patching the manager's process controls.
  _require(multiprocessing.get_start_method() == "fork", "the managed updater bench requires Linux fork")
  from openpilot.system.manager import process, process_config

  sources = ((process, MANAGER_PROCESS), (process_config, MANAGER_CONFIG))
  _require(all(Path(module.__file__).resolve() == checkout / relative for module, relative in sources), "the wrong manager modules were imported")
  updater = process_config.managed_processes["updated"]
  _require(isinstance(updater, process.PythonProcess) and not updater.enabled and updater.module == "openpilot.system.updated.updated",
           "the PC updater process configuration changed")
  # The stock updater is disabled on PC. Enable this exact entry alone.
  updater.enabled = True
  procs = {updater.name: updater}.values()
  active, stage, lock = _updater_paths(root)
  merged = stage / "merged"
  reader, writer = os.pipe()
  with os.fdopen(reader, "rb", buffering=0), os.fdopen(writer, "wb", buffering=0):
    module = _configure_updater(root, checkout, build, revision, writer)
    params = module.Params()

    def schedule(*, started: bool = False, blocked: bool = False):
      return process.ensure_running(procs, started, params, None, not_run=[updater.name] if blocked else [])

    try:
      _require(schedule(started=True) == [] and updater.proc is None, "the configured offroad rule started onroad")

      with _hold_lock(lock):
        _require(schedule(blocked=True) == [] and updater.proc is None and not stage.exists(), "manager started the deferred updater")
        _require(schedule() == [updater] and updater.proc is not None, "the collision probe did not start the updater")
        collided = updater.proc
        process.join_process(collided, 15)
        _require(collided.exitcode == 1 and not stage.exists(), "the contested updater did not exit cleanly before staging")

      _require(schedule() == [updater] and updater.proc is collided and not collided.is_alive() and not stage.exists(),
               "the stock manager unexpectedly restarted its dead updater handle")

      with _hold_lock(lock):
        _require(schedule(blocked=True) == [] and updater.proc is None and not stage.exists(), "deferral failed to clear the exited updater handle")

      _require(schedule() == [updater] and updater.proc is not None and updater.proc is not collided, "manager did not start a fresh updater")
      child = updater.proc
      ready = _read_report(reader)
      expected = {"phase": "ready", "build": build, "revision": revision, "origin": ORIGIN, "state": "idle", "failures": 0}
      _require(ready == expected and merged.is_mount(), "managed updater mounted the wrong app or never became ready")
      _observe_barrier(channel, LEASE_HELD)

      updater.signal(signal.SIGUSR1)
      offline = _read_report(reader)
      _require(offline == {**expected, "phase": "offline-check", "failures": 1}, "managed updater did not report the offline transport check")
      _require(_git(active, "rev-parse", "HEAD") == revision and not (stage / "finalized/.overlay_consistent").exists(),
               "managed offline check changed the active app or finalized an update")

      _require(schedule(started=True) == [], "the offroad updater remained eligible on transition")
      _require(updater.stop() == 0 and updater.proc is None and child.exitcode == 0, "the manager did not finish reaping the onroad updater")
      _require(merged.is_mount(), "the manager unexpectedly unmounted the stopped updater's overlay")
      _observe_barrier(channel, OVERLAY_LEFT_MOUNTED)
    finally:
      if updater.proc is not None:
        updater.stop(sig=signal.SIGKILL)
      if merged.is_mount():
        subprocess.run(["umount", str(merged)], env=ENV, check=True, timeout=15)
  with _hold_lock(lock):
    _require(not merged.is_mount(), "the managed updater did not release its teardown state")
  return {"revision": revision, "source_sha256": {path.as_posix(): hashlib.sha256((checkout / path).read_bytes()).hexdigest()
                                                  for path in (MANAGER_PROCESS, MANAGER_CONFIG, UPDATED)},
          "onroad_and_explicit_deferral_prevent_start": True, "premature_start_left_dead_handle": True,
          "deferral_cleared_dead_handle": True, "ready_after_release": ready, "offline_check": offline,
          "manager_reaped_updater": True, "overlay_outlived_updater_and_was_unmounted": True}


def _run_manager(root: Path, checkout: Path, build: str, revision: str, observe: Callable[[bytes], None] | None = None) -> dict:
  args = [sys.executable, "-B", str(Path(__file__).resolve()), "--child", str(root), str(checkout), build, revision]
  _, stage, _ = _updater_paths(root)
  merged = stage / "merged"
  parent, sender = socket.socketpair()
  with parent, sender:
    pass_fds = ()
    if observe is not None:
      pass_fds = (sender.fileno(),)
      args.append(str(pass_fds[0]))
    parent.settimeout(75)
    try:
      with subprocess.Popen(args, env=_bench_environment(root, checkout, build), cwd=root, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True, pass_fds=pass_fds) as worker:
        sender.close()
        try:
          if observe is not None:
            for event in (LEASE_HELD, OVERLAY_LEFT_MOUNTED):
              _require(parent.recv(1) == event, "the updater did not reach the expected exchange barrier")
              observe(event)
              parent.sendall(ACKNOWLEDGED)
          stdout, stderr = worker.communicate(timeout=150)
        except (BenchError, OSError, subprocess.TimeoutExpired) as exc:
          with suppress(ProcessLookupError):
            os.killpg(worker.pid, signal.SIGKILL)
          stdout, stderr = worker.communicate(timeout=15)
          raise BenchError(f"managed updater failed for {build}: {exc}\n{stdout[-2048:]}\n{stderr[-4096:]}") from exc
    finally:
      if merged.is_mount():
        subprocess.run(["umount", str(merged)], env=ENV, check=True, timeout=15)
    receipts = [line.removeprefix(RESULT_PREFIX) for line in stdout.splitlines() if line.startswith(RESULT_PREFIX)]
    _require(worker.returncode == 0 and len(receipts) == 1 and "couldn't get overlay lock" in stderr,
             f"managed updater fixture failed for {build} ({worker.returncode})\n{stdout[-2048:]}\n{stderr[-4096:]}")
    return json.loads(receipts[0])


def _exercise(checkout: Path, build: str, revision: str) -> dict:
  verify_checkout(checkout, revision)
  with TemporaryDirectory(prefix="rp75-updater-") as scratch:
    root = Path(scratch)
    _stage_checkout(root, checkout, build, revision)
    return _run_manager(root, checkout, build, revision)


def exercise_active(active: Path, build: str, revision: str, observe: Callable[[bytes], None]) -> dict:
  _require_bench()
  scratch_store(active, build).identity()
  with TemporaryDirectory(prefix="rp75-updater-run-", dir=active.parent) as scratch:
    return _run_manager(Path(scratch), active, build, revision, observe)


def main() -> None:
  _require_bench()
  if sys.argv[1:2] == ["--child"]:
    root, checkout, build, revision, *observer = sys.argv[2:]
    args = Path(root), Path(checkout), build, revision
    if observer:
      with socket.socket(fileno=int(observer[0])) as channel:
        channel.settimeout(35)
        result = _manager(*args, channel=channel)
    else:
      result = _manager(*args)
    print(RESULT_PREFIX + json.dumps(result), flush=True)
    return
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("checkouts", type=Path, help="parent of the exact native x86 worktrees")
  args = parser.parse_args()
  try:
    builds = {build: _exercise(args.checkouts.resolve() / build, build, revision) for build, revision in REVISIONS.items()}
    print(json.dumps({"scope": "single stock offroad manager entry and stock updater with isolated Linux storage and networking", "builds": builds},
                     indent=2, sort_keys=True))
  except (BenchError, InventoryError, OSError, subprocess.SubprocessError) as exc:
    parser.exit(1, f"RP-75 managed updater bench failed: {exc}\n")


if __name__ == "__main__":
  main()
