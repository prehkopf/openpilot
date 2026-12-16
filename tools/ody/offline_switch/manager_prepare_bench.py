"""Run exact manager preparation and offline registration cases with scratch identity and Params."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from app_exchange import DirectoryHandoff, HandoffStatus
from bench import BenchError, BootAttempt, Bundle
from bench_lifecycle import RUNTIME_MANIFEST, SettingsStore, StoreIdentity
from run_app_exchange import _stage_portable
from run_source_bench import BASELINE, REVISIONS
from sealed_storage import read_only_sealed
from settings_native import FIXTURES, MARKER, TIMER, scratch_store
from source_inventory import InventoryError
from updater_bench import ENV, ORIGIN, _git, _require, _require_bench


FIXTURE_ID = "rp75-device-fixture"
CONFLICTING_ID = "rp75-other-fixture"
UNREGISTERED = "UnregisteredDevice"


@dataclass(frozen=True)
class Case:
  cached: str | None = None
  persisted: bool = False
  auth_present: bool = True
  status: str = "matched"
  attempted_network: bool = False


CASES = {
  "persisted-only": Case(persisted=True),
  "cached-only": Case(cached=FIXTURE_ID),
  "conflicting-cache": Case(cached=CONFLICTING_ID, persisted=True, status="conflict"),
  "unregistered-cache": Case(cached=UNREGISTERED, persisted=True, status="unregistered"),
  "missing-auth-material": Case(persisted=True, auth_present=False, status="unregistered"),
  "missing-local-identity": Case(status="unregistered", attempted_network=True),
}


def _child(root: Path, build: str, mode: str, *, shared_store: bool = False) -> dict:
  active = Path.cwd()
  _require(root.resolve() == root and root.parent == active.parent and root.name.startswith("rp75-prepare-")
           and root.stat().st_mode & 0o077 == 0 and root.parent.stat().st_mode & 0o077 == 0 and active.name in (build, "active"),
           "manager prepare must run in a private portable-checkout fixture")
  _require(not Path.home().is_relative_to(active) and Path.home() == root, "manager home escaped its scratch case")
  _require(not shared_store or mode == "persisted-only", "shared manager preparation requires the matching identity fixture")
  store = scratch_store(active, build) if shared_store else SettingsStore(root / "params", f"rp75-{build}")
  _require(store.root.exists() == shared_store and all(os.environ.get(name) == value for name, value in store.environment().items()),
           "manager preparation opened an unexpected Params store")
  revision = REVISIONS[build]
  _require(_git(active, "rev-parse", "HEAD") == revision and _git(active, "branch", "--show-current") == build,
           "manager prepare selected the wrong exact checkout")

  from openpilot.common import params as params_module, settings_profile
  from openpilot.common.hardware import PC
  from openpilot.common.swaglog import cloudlog, ipchandler
  from openpilot.system.athena import registration
  from openpilot.system.manager import manager

  _require(PC and Path(params_module.lib._name).resolve() == active / "openpilot/common/libparams_c.so",
           "manager preparation loaded the wrong native Params implementation")
  source_hashes = {}
  for module in (manager, registration, settings_profile):
    path = Path(module.__file__).resolve()
    _require(path.is_relative_to(active), "manager preparation loaded an external module")
    source_hashes[path.relative_to(active).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()

  cloudlog.removeHandler(ipchandler)
  ipchandler.close()
  case = CASES[mode]
  params = params_module.Params()
  _require(Path(params.get_param_path()) == store.visible, "native Params disagrees with the selected case store")
  identity = store.identity()
  if shared_store:
    _require(params.get("DongleId") in (None, FIXTURE_ID), "shared store has an unexpected cached identity")
  if case.cached is not None:
    params.put("DongleId", case.cached, block=True)
  params.put("IsOffroad", True, block=True)
  persist = Path(registration.Paths.persist_root()) / "comma"
  _require(persist.resolve().is_relative_to(root), "registration path escaped scratch")
  if case.persisted:
    persist.mkdir(parents=True)
    (persist / "dongle_id").write_text(FIXTURE_ID + "\n")

  attempts = 0
  elapsed = 0.0

  def denied_registration(*args, **kwargs):
    nonlocal attempts
    attempts += 1
    raise OSError("network is disabled in this fixture")

  def expire_retry(_seconds):
    nonlocal elapsed
    elapsed += 61.0

  if case.auth_present:
    # Exercise the material-present branch with an in-memory marker. Never load real keys.
    registration.get_key_pair = lambda: (None, None, object())
  registration.api_get = denied_registration
  registration.jwt = SimpleNamespace(encode=lambda *args, **kwargs: None)
  registration.Spinner = lambda: SimpleNamespace(update=lambda *args: None, close=lambda: None)
  registration.HARDWARE = SimpleNamespace(get_imei=lambda: "fixture", get_serial=lambda: "fixture")
  registration.time = SimpleNamespace(monotonic=lambda: elapsed, sleep=expire_retry)
  manager.save_bootlog = lambda: None
  manager.Paths.shm_path = staticmethod(lambda: str(root / "shm"))

  def unexpected_services():
    raise BenchError("prepare entered the normal manager runtime")

  manager.manager_thread = unexpected_services
  manager.main()
  effective = os.environ.get("DONGLE_ID")
  status = "matched" if effective == FIXTURE_ID else "unregistered" if effective == UNREGISTERED else "conflict"
  _require(status == case.status and attempts == int(case.attempted_network), f"unexpected offline registration outcome for {mode}")
  expected_saved = None if case.attempted_network else effective
  _require(params.get("DongleId") == expected_saved, "registration did not leave the expected synthetic saved state")
  _require((params.get("GitBranch"), params.get("GitCommit"), params.get("GitRemote")) == (build, revision, ORIGIN),
           "prepare did not publish the exact selected Git identity")
  profile, timer, preferences = FIXTURES[build]
  expected = {"IsOffroad": None, MARKER: profile, **(preferences if shared_store else {TIMER: timer})}
  _require(all(params.get(key) == value for key, value in expected.items()) and store.identity() == identity,
           "manager preparation did not initialize the selected profile and clear transient settings")
  return {"effective_state": status, "cached_state": "missing" if expected_saved is None else status,
          "network_path_entered": bool(attempts), "prepare_completed": True, "ready_for_offline_identity": status == "matched",
          "source_sha256": source_hashes, **({"settings_directory": list(identity)} if shared_store else {})}


def _run_case(active: Path, build: str, mode: str, lease: int | None = None, *, settings_identity: StoreIdentity | None = None) -> dict:
  with TemporaryDirectory(prefix="rp75-prepare-", dir=active.parent) as state:
    store = scratch_store(active, build) if settings_identity is not None else SettingsStore(Path(state) / "params", f"rp75-{build}")
    imports = (active, active / "msgq_repo", active / "opendbc_repo")
    env = dict(ENV, HOME=state, PYTHONPATH=os.pathsep.join(map(str, imports)), PREPAREONLY="1", **store.environment())
    command = [sys.executable, "-B", str(Path(__file__).resolve()), "--child", state, build, mode]
    if settings_identity is not None:
      command.append("--shared-store")
    result = subprocess.run(command, cwd=active, env=env, capture_output=True, text=True, check=False, timeout=30,
                            pass_fds=() if lease is None else (lease,))
    _require(result.returncode == 0, f"manager preparation failed for {build}/{mode}\n{result.stderr[-4000:]}")
    receipt = json.loads(result.stdout)
    if settings_identity is not None:
      _require(receipt.pop("settings_directory", None) == list(settings_identity) and store.identity() == settings_identity,
               "manager preparation did not use the same native settings directory")
      receipt["settings_directory_preserved"] = True
    return receipt


def mark_prebuilt(bundle: Bundle) -> Bundle:
  prebuilt = bundle.root / "prebuilt"
  if prebuilt.exists():
    return bundle
  # This already-built fixture must not refresh its Git index during manager prepare.
  prebuilt.touch(exist_ok=False)
  marker_digest = hashlib.sha256(b"").hexdigest()
  path = bundle.root / RUNTIME_MANIFEST
  manifest = json.loads(path.read_bytes())
  manifest["artifacts"]["prebuilt"] = marker_digest
  data = json.dumps(manifest, sort_keys=True).encode()
  path.write_bytes(data)
  return replace(bundle, files={**bundle.files, "prebuilt": marker_digest, RUNTIME_MANIFEST: hashlib.sha256(data).hexdigest()})


class IdentityRefused(Exception):
  def __init__(self, attempt: BootAttempt, receipt: dict):
    self.attempt = attempt
    self.receipt = receipt


def _exercise_handoff(root: Path, bundles: dict[str, Bundle]) -> dict:
  def parked():
    return HandoffStatus(parked=True, runtime_stopped=True, observed_at=time.monotonic())

  controller = DirectoryHandoff.create(root, BASELINE, bundles, parked)

  def prepare(attempt: BootAttempt, lease: int, mode: str) -> None:
    receipt = _run_case(controller.active, attempt.build, mode, lease)
    if not receipt["ready_for_offline_identity"]:
      raise IdentityRefused(attempt, receipt)

  controller.check_boot(lambda attempt, lease: prepare(attempt, lease, "persisted-only"), build=BASELINE)
  cases = {}
  for candidate, mode in {"ody-test": "missing-local-identity", "ody-next": "conflicting-cache"}.items():
    try:
      controller.check_boot(lambda attempt, lease, mode=mode: prepare(attempt, lease, mode), build=candidate)
    except IdentityRefused as fault:
      _require(fault.attempt.build == candidate and fault.receipt["prepare_completed"], "unexpected refusal during trial preparation")
      pending = json.loads(controller.selector.state.read_bytes())
      _require(pending["build"] == candidate and pending["attempt"] == fault.attempt.token, "refusal did not leave the trial pending")
      reserved = controller.rollback.stat().st_ino
      controller = DirectoryHandoff(controller.root, BASELINE, bundles, parked)
      restored, _ = controller.check_boot(lambda attempt, lease: prepare(attempt, lease, "persisted-only"))
      _require(restored.build == BASELINE and controller.active.stat().st_ino == reserved,
               "identity refusal did not restore the pre-staged Kennesaw copy")
      cases[candidate] = {"refused_case": mode, "refused_identity": fault.receipt["effective_state"],
                          "pending_trial_verified_before_recovery": True, "kennesaw_prepared_from_reserved_copy": True}
    else:
      raise BenchError(f"the {candidate} trial confirmed without the expected local identity")
  return cases


def run(checkouts: Path) -> dict:
  report = {}
  bundles = {}
  with TemporaryDirectory(prefix="rp75-real-app-") as scratch:
    root = Path(scratch)
    sealed = root / "sealed"
    sealed.mkdir(mode=0o700)
    for build, revision in REVISIONS.items():
      bundle = mark_prebuilt(_stage_portable(checkouts / build, build, sealed / build))
      bundles[build] = bundle
      report[build] = {"revision": revision, "cases": {mode: _run_case(bundle.root, build, mode) for mode in CASES}}
      bundle.verify()
    with read_only_sealed(sealed):
      handoff = _exercise_handoff(root, bundles)
  return {"scope": "exact portable x86 manager prepare and registration with synthetic offline identity",
          "builds": report, "unconfirmed_identity_trial_recovery": handoff}


def main() -> None:
  _require_bench()
  if sys.argv[1:2] == ["--child"]:
    _, _, root, build, mode, *options = sys.argv
    _require(options in ([], ["--shared-store"]), "unexpected manager fixture arguments")
    print(json.dumps(_child(Path(root), build, mode, shared_store=bool(options))))
    return
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("checkouts", type=Path, help="parent of the exact built native x86 worktrees")
  args = parser.parse_args()
  try:
    print(json.dumps(run(args.checkouts.resolve()), indent=2, sort_keys=True))
  except (BenchError, InventoryError, OSError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
    parser.exit(1, f"RP-75 manager prepare bench failed: {exc}\n")


if __name__ == "__main__":
  main()
