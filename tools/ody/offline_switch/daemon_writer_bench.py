"""Run the pinned manager's detached process controls against isolated Params writers."""

import argparse
import hashlib
import json
import os
import select
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import ExitStack, suppress
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from app_exchange import DirectoryHandoff, HandoffStatus
from bench import BenchError, BootAttempt
from bench_lifecycle import RUNTIME_MANIFEST, SettingsStore
from run_app_exchange import _stage
from run_source_bench import BASELINE, REVISIONS
from settings_native import run_settings, scratch_store
from source_inventory import InventoryError
from updater_bench import ENV, _require, _require_bench


WRITERS = {
  "manage_athenad": ("openpilot.system.athena.manage_athenad", "AthenadPid", "LastAthenaPingTime", 4101),
  "manage_sunnylinkd": ("openpilot.sunnypilot.sunnylink.athena.manage_sunnylinkd", "SunnylinkdPid", "LastSunnylinkPingTime", 4102),
}
FIXTURE_MODULE = "daemon_writer_bench"
MANAGER_DIR = Path("openpilot/system/manager")


def _fixture_store(root: Path, build: str) -> SettingsStore:
  active = Path.cwd()
  store = scratch_store(active, build)
  _require(root.parent == active.parent and root.name.startswith("rp75-writers-") and root.resolve() == root
           and root.stat().st_mode & 0o077 == 0, "writer state is outside its private handoff")
  manifest = json.loads((active / RUNTIME_MANIFEST).read_bytes())
  _require((manifest["build"], manifest["revision"]) == (build, REVISIONS[build]), "writer opened the wrong app")
  _require(all(os.environ.get(key) == value for key, value in store.environment().items()), "writer settings environment escaped scratch")
  return store


def _writer(root: Path, build: str, name: str) -> None:
  from openpilot.common import params as params_module

  store = _fixture_store(root, build)
  identity = store.identity()
  params = params_module.Params()
  _require(Path(params_module.lib._name).resolve() == Path.cwd() / "openpilot/common/libparams_c.so"
           and Path(params.get_param_path()) == store.visible, "writer loaded a different native store")
  _, _, key, value = WRITERS[name]
  (root / f"{name}.ready").touch(exist_ok=False)
  deadline = time.monotonic() + 45
  while not (root / f"{name}.stop").exists() and time.monotonic() < deadline:
    if (root / f"{name}.write").exists() and params.get(key) != value:
      _require(store.identity() == identity, "writer's selected store changed")
      params.put(key, value, block=True)
    time.sleep(0.02)


def _wait_until(predicate: Callable[[], bool], message: str) -> None:
  deadline = time.monotonic() + 12
  while not predicate():
    _require(time.monotonic() < deadline, message)
    time.sleep(0.02)


def _manager(root: Path, build: str) -> dict:
  store = _fixture_store(root, build)
  from openpilot.common.swaglog import cloudlog, ipchandler
  from openpilot.system.manager import manager, process, process_config

  cloudlog.removeHandler(ipchandler)
  ipchandler.close()
  sources = {}
  for module in (manager, process, process_config):
    path = Path(module.__file__).resolve()
    _require(path.parent == Path.cwd() / MANAGER_DIR, "wrong manager source imported")
    sources[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()

  entries = process_config.managed_processes
  spawned = {}

  def start_fixture(name, args, **kwargs):
    _require(args == ["python", "-m", FIXTURE_MODULE] and kwargs["preexec_fn"] is os.setpgrp,
             "pinned daemon launch changed")
    # The platform-boundary substitute is only the subprocess payload. Keep stock setpgrp and stdio.
    child_env = dict(os.environ, RP75_WRITER_NAME=name)
    child = subprocess.Popen(args, **kwargs, env=child_env)
    spawned[name] = child
    return child

  try:
    for name, (module_name, pid_key, _, _) in WRITERS.items():
      entry = entries[name]
      _require(isinstance(entry, process.DaemonProcess) and (entry.module, entry.param_name) == (module_name, pid_key),
               f"pinned daemon registration changed for {name}")
      entry.module = FIXTURE_MODULE
      process.subprocess = SimpleNamespace(Popen=partial(start_fixture, name))
      entry.start()
      child = spawned[name]
      _wait_until((root / f"{name}.ready").is_file, f"{name} fixture did not become ready")
      _require(entry.params.get(pid_key) == child.pid and Path(entry.params.get_param_path()) == store.visible
               and os.getpgid(child.pid) == child.pid != os.getpgrp(), "daemon did not retain its own group and selected store")
    manager.manager_cleanup()
    _require(all(child.poll() is None for child in spawned.values()), "stock manager cleanup stopped a detached fixture")
    return {"pids": {name: child.pid for name, child in spawned.items()}, "source_sha256": sources}
  except BaseException:
    for child in spawned.values():
      if child.poll() is None:
        child.kill()
      child.wait(timeout=5)
    raise


def _blocked(controller: DirectoryHandoff, revision: str) -> None:
  journal = controller.selector.state.read_bytes()
  app = controller.active.stat().st_ino
  for change in (lambda: controller.choose(BASELINE), controller.begin_boot):
    try:
      change()
    except BenchError as exc:
      if str(exc) != "prior runtime must be stopped before exchange":
        raise
    else:
      raise BenchError("exchange admitted a surviving settings writer")
  _require(controller.selector.state.read_bytes() == journal and controller.active.stat().st_ino == app
           and json.loads((controller.active / RUNTIME_MANIFEST).read_bytes())["revision"] == revision,
           "refusal changed the exchange or app")


def _inactive_settings(active: Path, selected: str) -> dict:
  snapshot = {}
  for build in REVISIONS.keys() - {selected}:
    store = scratch_store(active, build)
    if not store.root.exists():
      snapshot[build] = None
      continue
    keys = [key for _, pid_key, ping_key, _ in WRITERS.values() for key in (pid_key, ping_key)]
    paths = [store.visible / key for key in keys]
    snapshot[build] = (store.identity(), [path.read_bytes() if path.is_file() else None for path in paths])
  return snapshot


def _probe(controller: DirectoryHandoff, attempt: BootAttempt, writers: dict[str, int]) -> dict:
  active = controller.active
  store = scratch_store(active, attempt.build)
  settings_identity = store.identity()
  inactive = _inactive_settings(active, attempt.build)
  with TemporaryDirectory(prefix="rp75-writers-", dir=controller.root) as scratch, ExitStack() as owned:
    root = Path(scratch)
    parent, sender = socket.socketpair(type=socket.SOCK_SEQPACKET)
    owned.enter_context(parent)
    owned.enter_context(sender)
    imports = (active, active / "opendbc_repo", active / "msgq_repo", Path(__file__).resolve().parent)
    env = dict(ENV, PATH=f"{Path(sys.executable).parent}:{ENV['PATH']}", PYTHONPATH=os.pathsep.join(map(str, imports)),
               HOME=str(root), PYTHONDONTWRITEBYTECODE="1", RP75_WRITER_ROOT=str(root), RP75_WRITER_BUILD=attempt.build, **store.environment())
    command = [sys.executable, "-B", str(Path(__file__).resolve()), "--manager", str(sender.fileno())]
    worker = owned.enter_context(subprocess.Popen(command, cwd=active, env=env, start_new_session=True, pass_fds=(sender.fileno(),)))
    sender.close()
    parent.settimeout(35)
    try:
      receipt = json.loads(parent.recv(4096))
      _require(receipt["pids"].keys() == WRITERS.keys(), "owned manager did not report both detached writers")
      for name, pid in receipt["pids"].items():
        writers[name] = os.pidfd_open(pid)
      _require(worker.wait(timeout=10) == 0 and not select.select(list(writers.values()), [], [], 0)[0],
               "a fixture writer failed to survive exit of the manager owner")
      _blocked(controller, attempt.revision)

      for name, (_, _, key, value) in WRITERS.items():
        (root / f"{name}.write").touch(exist_ok=False)
        setting = store.visible / key
        _wait_until(lambda setting=setting, value=value: setting.is_file() and setting.read_bytes() == str(value).encode(),
                    f"{name} did not write after manager exit")
        (root / f"{name}.stop").touch(exist_ok=False)
        _require(bool(select.select([writers[name]], [], [], 10)[0]), f"{name} did not stop")
        if name == "manage_athenad":
          _blocked(controller, attempt.revision)

      _require(store.identity() == settings_identity, "the detached writer replaced the selected settings store")
      _require(_inactive_settings(active, attempt.build) == inactive, "a daemon changed an inactive build's settings")
      return {"revision": attempt.revision, "source_sha256": receipt["source_sha256"], "detached_writers": sorted(WRITERS),
              "writes_after_manager_exit_verified": True, "inactive_settings_unchanged_before_recovery": True,
              "exchange_and_recovery_refused_with_two_then_one_writer": True}
    finally:
      # Use acquired handles only. Fixture writers also have a bounded self-exit before receipt.
      for fd in writers.values():
        with suppress(ProcessLookupError):
          signal.pidfd_send_signal(fd, signal.SIGKILL)
        os.close(fd)
      writers.clear()
      if worker.poll() is None:
        worker.kill()
        worker.wait(timeout=10)


class TrialUnconfirmed(Exception):
  def __init__(self, attempt: BootAttempt):
    self.attempt = attempt


def run(checkouts: Path) -> dict:
  writers = {}
  initialized = set()

  def status():
    handles = list(writers.values())
    return HandoffStatus(parked=True, runtime_stopped=len(select.select(handles, [], [], 0)[0]) == len(handles), observed_at=time.monotonic())

  with TemporaryDirectory(prefix="rp75-real-app-") as scratch:
    root = Path(scratch)
    bundles = {build: _stage(checkouts / build, build, root / build) for build in REVISIONS}
    controller = DirectoryHandoff.create(root, BASELINE, bundles, status)

    def settings(attempt, lease):
      build = attempt.build
      run_settings(controller.active, build, attempt.revision, lease, phase="resume" if build in initialized else "initialize")
      initialized.add(build)
      if build != BASELINE:
        raise TrialUnconfirmed(attempt)

    baseline, _ = controller.check_boot(settings, build=BASELINE)
    evidence = {BASELINE: _probe(controller, baseline, writers)}
    for build in ("ody-test", "ody-next"):
      try:
        controller.check_boot(settings, build=build)
      except TrialUnconfirmed as trial:
        _require(trial.attempt.build == build, "the wrong candidate entered the pending trial")
        reserve = controller.rollback.stat().st_ino
        evidence[build] = _probe(controller, trial.attempt, writers)
      else:
        raise BenchError("the candidate was not left pending for recovery")
      recovered, _ = controller.check_boot(settings)
      _require(recovered.build == BASELINE and controller.active.stat().st_ino == reserve, "recovery did not use the protected Kennesaw copy")
      evidence[build]["protected_kennesaw_recovery_after_both_writers_stopped"] = True

    baseline_store = scratch_store(controller.active, BASELINE)
    for _, _, key, _ in WRITERS.values():
      _require(not (baseline_store.visible / key).exists(), "candidate daemon telemetry entered the recovered Kennesaw store")
    return {"scope": "exact stock daemon process controls with network-disabled PC Params fixtures and real directory handoff",
            "builds": evidence, "candidate_writes_isolated_from_recovered_kennesaw": True}


def main() -> None:
  _require_bench()
  if root := os.environ.get("RP75_WRITER_ROOT"):
    build = os.environ["RP75_WRITER_BUILD"]
    if sys.argv[1:2] == ["--manager"]:
      with socket.socket(fileno=int(sys.argv[2])) as channel:
        channel.sendall(json.dumps(_manager(Path(root), build)).encode())
    else:
      _writer(Path(root), build, os.environ["RP75_WRITER_NAME"])
    return
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("checkouts", type=Path, help="parent of the exact built native x86 worktrees")
  args = parser.parse_args()
  try:
    print(json.dumps(run(args.checkouts.resolve()), indent=2, sort_keys=True))
  except (BenchError, InventoryError, OSError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
    parser.exit(1, f"RP-75 daemon writer bench failed: {exc}\n")


if __name__ == "__main__":
  main()
