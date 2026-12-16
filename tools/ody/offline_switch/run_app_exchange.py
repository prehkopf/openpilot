"""Exercise an actual app directory exchange with verified PC model payloads."""

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from contextlib import ExitStack, nullcontext
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from app_exchange import DirectoryHandoff, HandoffStatus, _require_unmounted_scratch
from bench import AGNOS_MANIFEST, PANDA_APP, PANDA_BOOTSTUB, BenchError, BootAttempt, Bundle
from bench_lifecycle import RUNTIME_MANIFEST, StoreIdentity, run_models
from managed_updater_bench import LEASE_HELD, OVERLAY_LEFT_MOUNTED, exercise_active
from panda_firmware import verify_h7
from portable_source_bench import _files_bytes, _git, prepare_checkout, stage_runtime, tracked_links
from run_source_bench import BASELINE, PLATFORM_FILES, REVISIONS
from runtime_inventory import inventory
from sealed_storage import read_only_sealed, share_sealed_files, verify_private_copy
from settings_native import run_settings, scratch_store
from source_inventory import InventoryError, verify_checkout
from updater_bench import ORIGIN, _require_bench
from updater_destination_bench import verify_destination_faults


class UnconfirmedTrial(Exception):
  """The bench withheld acknowledgement after a candidate made a settings write."""


def _stage(checkout: Path, name: str, destination: Path) -> Bundle:
  report = inventory(checkout, name, "x86_64")
  # Isolated worktrees may contain pinned submodules without marking them active.
  environment = dict(os.environ, INCLUDE_BIG_MODEL="1")
  config_count = int(environment.get("GIT_CONFIG_COUNT", "0"))
  environment[f"GIT_CONFIG_KEY_{config_count}"] = "submodule.active"
  environment[f"GIT_CONFIG_VALUE_{config_count}"] = "."
  environment["GIT_CONFIG_COUNT"] = str(config_count + 1)
  release_list = subprocess.check_output([sys.executable, "-B", "tools/release/release_files.py"], cwd=checkout,
                                         env=environment)
  files = {os.fsdecode(path): os.fsdecode(path) for path in release_list.split(b"\0") if path}
  files.update({path: path for path in report["artifacts"]})
  files.update(PLATFORM_FILES)
  hashes = {}
  for relative, source in sorted(files.items()):
    original = (checkout / source).resolve()
    if not original.is_relative_to(checkout) or not original.is_file():
      raise BenchError(f"release path does not resolve to a regular checkout file: {source}")
    if Path(relative).is_absolute() or ".." in Path(relative).parts:
      raise BenchError(f"invalid bundle path: {relative}")
    target = destination / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(original, target)
    with target.open("rb") as stream:
      digest = hashlib.file_digest(stream, "sha256").hexdigest()
    expected = report["artifacts"].get(source)
    if expected and expected["sha256"] != digest:
      raise BenchError(f"artifact changed during staging: {source}")
    hashes[relative] = digest
  verify_checkout(checkout, REVISIONS[name])
  for bundled, runtime in PLATFORM_FILES.items():
    if hashes[bundled] != hashes[runtime]:
      raise BenchError(f"staged platform record differs from the app's runtime file: {runtime}")
  verify_h7(checkout / "panda", (destination / PANDA_APP).read_bytes(), (destination / PANDA_BOOTSTUB).read_bytes())
  manifest = json.dumps({"build": name, "revision": REVISIONS[name], "artifacts": hashes}, sort_keys=True).encode()
  (destination / RUNTIME_MANIFEST).write_bytes(manifest)
  hashes[RUNTIME_MANIFEST] = hashlib.sha256(manifest).hexdigest()
  return Bundle(destination, REVISIONS[name], hashes)


def _stage_portable(checkout: Path, name: str, destination: Path) -> Bundle:
  revision = REVISIONS[name]
  source = prepare_checkout(checkout, destination, name, revision)
  runtime = stage_runtime(checkout, destination, name)
  for bundled, original in PLATFORM_FILES.items():
    target = destination / bundled
    target.parent.mkdir(exist_ok=True)
    shutil.copy2(destination / original, target)
  verify_h7(destination / "panda", (destination / PANDA_APP).read_bytes(), (destination / PANDA_BOOTSTUB).read_bytes())

  links = tracked_links(destination, source["inventory"])
  hashes = {}
  for path in destination.rglob("*"):
    if path.is_symlink() or path.is_dir():
      continue
    if not path.is_file():
      raise BenchError(f"unexpected portable bundle entry: {path.relative_to(destination)}")
    with path.open("rb") as stream:
      hashes[path.relative_to(destination).as_posix()] = hashlib.file_digest(stream, "sha256").hexdigest()
  if any(hashes[name] != artifact["sha256"] for name, artifact in runtime["artifacts"].items()):
    raise BenchError("portable bundle differs from the inventoried native runtime")
  if any(hashes[bundled] != hashes[original] for bundled, original in PLATFORM_FILES.items()):
    raise BenchError("portable platform record differs from runtime files")
  manifest = json.dumps({"build": name, "revision": revision, "artifacts": hashes, "symlinks": links}, sort_keys=True).encode()
  with (destination / RUNTIME_MANIFEST).open("xb") as stream:
    stream.write(manifest)
  hashes[RUNTIME_MANIFEST] = hashlib.sha256(manifest).hexdigest()
  return Bundle(destination, revision, hashes, links)


def _check_git_identity(active: Path, build: str, revision: str) -> None:
  identity = {
    ("rev-parse", "HEAD"): revision,
    ("branch", "--show-current"): build,
    ("remote", "get-url", "origin"): ORIGIN,
  }
  for args, expected in identity.items():
    if _git(active, *args).decode().strip() != expected:
      raise BenchError(f"active portable checkout lost Git identity: {args[0]}")
  status = _git(active, "submodule", "status", "--recursive").splitlines()
  if not status or not all(line.startswith(b" ") for line in status):
    raise BenchError("active portable checkout lost an initialized recursive pin")


def _parked_fixture() -> HandoffStatus:
  return HandoffStatus(parked=True, runtime_stopped=True, observed_at=time.monotonic())


def _check_managed_resume(controller: DirectoryHandoff, attempt: BootAttempt, settings_identity: StoreIdentity) -> dict:
  active, build = controller.active, attempt.build
  store = scratch_store(active, build)
  journal = controller.selector.state.read_bytes()
  blocked = {}

  def check_interlock(event: bytes) -> None:
    label, reason = {LEASE_HELD: ("updater_lease", "busy lock: updater.lock"),
                     OVERLAY_LEFT_MOUNTED: ("lingering_overlay", "a mount remains in the handoff tree")}[event]
    probe = "ody-test" if build == BASELINE else BASELINE
    try:
      controller.choose(probe)
    except BenchError as exc:
      if str(exc) != reason:
        raise
    else:
      raise BenchError(f"exchange accepted a new selection with {label} present")
    if controller.selector.state.read_bytes() != journal:
      raise BenchError("refused exchange changed the confirmed selection")
    blocked[label] = True

  updater = exercise_active(active, build, attempt.revision, check_interlock)
  _require_unmounted_scratch(controller.root)
  if store.identity() != settings_identity:
    raise BenchError("updater reopened a different settings directory")
  for key, expected in {"UpdaterTargetBranch": build.encode(), "UpdaterState": b"idle", "UpdateFailedCount": b"1"}.items():
    if (store.visible / key).read_bytes() != expected:
      raise BenchError(f"stock updater did not publish {key} in the active settings store")
  replace(controller.bundles[build], root=active).verify()
  return {"managed_updater": updater, "refused_exchanges": blocked, "settings_directory_preserved": True,
          "active_bundle_verified_after_unmount": True}


def run(root: Path, *, portable: bool = False, shared_sealed: bool = False, managed_updater: bool = False,
        destination_faults: bool = False, guarded_handoff: bool = False) -> dict:
  if sys.platform != "linux" or Path("/AGNOS").exists() or platform.machine() != "x86_64":
    raise BenchError("the app exchange is for an off-device Linux x86 bench")
  if destination_faults or guarded_handoff:
    managed_updater = True
  if managed_updater:
    shared_sealed = True
  if shared_sealed:
    portable = True
  if portable:
    _require_bench()
  root = root.resolve()
  with TemporaryDirectory(prefix="rp75-real-app-") as scratch, ExitStack() as mount:
    session = Path(scratch)
    stage = _stage_portable if portable else _stage
    sealed = session / "sealed" if shared_sealed else session
    sealed.mkdir(exist_ok=True)
    bundles = {name: stage(root / name, name, sealed / name) for name in REVISIONS}
    if guarded_handoff:
      from guarded_runtime_bench import guarded_runtime
      from manager_prepare_bench import mark_prebuilt

      bundles = {build: mark_prebuilt(bundle) for build, bundle in bundles.items()}
    storage = None
    if shared_sealed:
      storage = share_sealed_files(sealed, bundles.values())
      mount.enter_context(read_only_sealed(sealed))
      print(f"Read-only sealed set available at {sealed}", file=sys.stderr, flush=True)
    fixture = mount.enter_context(guarded_runtime(root, bundles[BASELINE])) if guarded_handoff else None
    status = fixture.monitor.status if fixture is not None else _parked_fixture
    platform_guard = fixture.platform_guard if fixture is not None else None
    handoff = DirectoryHandoff.create(session, BASELINE, bundles, status, platform_guard=platform_guard)
    if shared_sealed:
      verify_private_copy(handoff.rollback, bundles[BASELINE])
    initialized_settings = set()
    destination_checks = {}

    def checked_boot(expected: str, controller: DirectoryHandoff, *, choose: bool) -> dict:
      def check(attempt: BootAttempt, lease: int) -> tuple[dict, list[str], StoreIdentity, dict | None]:
        if (attempt.build, attempt.revision) != (expected, REVISIONS[expected]):
          raise BenchError(f"wrong active application: expected {expected}, got {attempt.build} {attempt.revision}")
        if portable:
          _check_git_identity(controller.active, expected, attempt.revision)
        if shared_sealed:
          verify_private_copy(controller.active, bundles[expected])
        phase = "resume" if expected in initialized_settings else "initialize"
        settings, directory_identity = run_settings(controller.active, expected, attempt.revision, lease, phase=phase)
        manager = fixture.prepare_manager(controller.active, attempt, lease, directory_identity) if fixture is not None else None
        models = run_models(controller.active, attempt, lease, bundles[expected].files[RUNTIME_MANIFEST], session / "cache" / expected,
                            settings_identity=directory_identity)
        settings["model_smoke_settings_directory_verified"] = True
        return settings, models, directory_identity, manager

      with fixture.monitor.watch() if fixture is not None else nullcontext():
        attempt, (settings, model_smoke, identity, manager) = controller.check_boot(check, build=expected if choose else None)
      initialized_settings.add(expected)
      result = {"build": attempt.build, "revision": attempt.revision, "settings": settings, "model_smoke": model_smoke}
      if manager is not None:
        result["manager_prepare"] = manager
      if destination_faults and expected not in destination_checks:
        destination_checks[expected] = verify_destination_faults(controller, attempt)
      if managed_updater:
        result["post_confirmation"] = _check_managed_resume(controller, attempt, identity)
      if fixture is not None:
        print(f"Guarded runtime verified for {attempt.build}, recovery={not choose}", file=sys.stderr, flush=True)
      return result

    selected = []
    for build in (BASELINE, "ody-test", BASELINE, "ody-next", BASELINE, "ody-test", "ody-next", "ody-test", BASELINE):
      selected.append(checked_boot(build, handoff, choose=True))

    interrupted = {}
    reserved_inodes = {}
    trial_faults = {}

    def interrupt_trial(attempt: BootAttempt, lease: int) -> None:
      settings, _ = run_settings(handoff.active, attempt.build, attempt.revision, lease, phase="unconfirmed")
      interrupted[attempt.build] = settings
      if portable:
        _check_git_identity(handoff.active, attempt.build, attempt.revision)
        reserved_inodes[attempt.build] = handoff.rollback.stat().st_ino
      if shared_sealed:
        verify_private_copy(handoff.active, bundles[attempt.build])
        verify_private_copy(handoff.rollback, bundles[BASELINE])
      if fixture is not None:
        trial_faults[attempt.build] = fixture.apply_fault(attempt.build)
        return
      if shared_sealed:
        if (bundles[attempt.build].root / AGNOS_MANIFEST).stat().st_nlink < 2:
          raise BenchError("fault injection requires a shared sealed platform file")
        with (handoff.active / AGNOS_MANIFEST).open("ab") as stream:
          stream.write(b"\nRP-75 scratch integrity fault\n")
      raise UnconfirmedTrial

    recovered = {}
    for candidate in ("ody-test", "ody-next"):
      try:
        with fixture.monitor.watch() if fixture is not None else nullcontext():
          handoff.check_boot(interrupt_trial, build=candidate)
      except UnconfirmedTrial:
        if candidate not in interrupted:
          raise BenchError(f"unexpected active build in unconfirmed trial for {candidate}") from None
      except BenchError as exc:
        if fixture is None or str(exc) != trial_faults.get(candidate):
          raise
      else:
        raise BenchError(f"the interrupted trial confirmed for {candidate}")
      handoff = DirectoryHandoff(handoff.root, BASELINE, bundles, status, platform_guard=platform_guard)
      if fixture is not None:
        pending = handoff.selector.state.read_bytes()
        active_inode = handoff.active.stat().st_ino
        try:
          handoff.begin_boot()
        except BenchError as exc:
          if str(exc) != trial_faults[candidate]:
            raise
        else:
          raise BenchError(f"recovery admitted the still-active fixture fault for {candidate}")
        if handoff.selector.state.read_bytes() != pending or handoff.active.stat().st_ino != active_inode:
          raise BenchError("refused guarded recovery changed the active app or pending journal")
        fixture.restore_evidence()
      recovered[candidate] = {"unconfirmed_settings_write": interrupted[candidate], **checked_boot(BASELINE, handoff, choose=False)}
      if portable:
        if handoff.active.stat().st_ino != reserved_inodes[candidate]:
          raise BenchError("portable fallback did not restore the reserved baseline directory")
        recovered[candidate]["restored_reserved_directory"] = True
      if fixture is not None:
        recovered[candidate]["confirmation_and_recovery_refused"] = trial_faults[candidate]
      elif shared_sealed:
        recovered[candidate]["active_corruption_left_sealed_set_intact"] = True

    for bundle in bundles.values():
      bundle.verify()
    report = {"scope": "native x86 model smoke from exchanged scratch application directories",
              "selected": selected, "unconfirmed_trial_fallbacks": recovered,
              "regular_files_per_bundle": {name: len(bundle.files) for name, bundle in bundles.items()}}
    if portable:
      report["scope"] += " including portable Git, LFS and exact tracked symlinks"
      report["portable_bundles"] = {name: {"symlinks": bundle.links, "runtime_manifest_sha256": bundle.files[RUNTIME_MANIFEST],
                                           "allocated_bytes": _files_bytes(bundle.root)} for name, bundle in bundles.items()}
    if storage is not None:
      report["scope"] += " with a shared read-only sealed set and independent writable copies"
      largest = max(entry["allocated_bytes"] for entry in report["portable_bundles"].values())
      report["shared_sealed_storage"] = {**storage, "sealed_plus_three_copies_bytes": storage["allocated_bytes_after"] + 3 * largest,
                                         "sealed_mount_read_only": True, "active_and_reserved_copies_verified_unshared": True}
    if managed_updater:
      report["scope"] += " with the exact stock updater controlled after each confirmed handoff"
    if destination_faults:
      report["updater_destination_faults"] = destination_checks
    if guarded_handoff:
      report["scope"] += " with synthetic parked and platform evidence and exact manager prepare on the selected Params store"
    return report


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("root", type=Path, help="directory containing the three verified and built x86 worktrees")
  parser.add_argument("--portable", action="store_true", help="include exact local Git, LFS and tracked symlinks in the validated exchange")
  parser.add_argument("--shared-sealed", action="store_true", help="share duplicate bytes inside the read-only portable sealed set")
  parser.add_argument("--managed-updater", action="store_true", help="verify stock updater interlocks after each confirmed shared-set handoff")
  parser.add_argument("--destination-faults", action="store_true", help="exercise persisted updater destination faults before managed startup")
  parser.add_argument("--guarded-handoff", action="store_true", help="run the full portable matrix with parked, platform and manager checks")
  args = parser.parse_args()
  try:
    report = run(args.root, portable=args.portable, shared_sealed=args.shared_sealed, managed_updater=args.managed_updater,
                 destination_faults=args.destination_faults, guarded_handoff=args.guarded_handoff)
  except (BenchError, InventoryError, OSError, subprocess.SubprocessError) as exc:
    parser.exit(1, f"App exchange bench failed: {exc}\n")
  print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
  main()
