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
from pathlib import Path
from tempfile import TemporaryDirectory

from app_exchange import DirectoryHandoff, HandoffStatus
from bench import PANDA_APP, PANDA_BOOTSTUB, BenchError, BootAttempt, Bundle
from bench_lifecycle import RUNTIME_MANIFEST, run_models
from panda_firmware import verify_h7
from run_source_bench import BASELINE, PLATFORM_FILES, REVISIONS
from runtime_inventory import inventory
from settings_native import run_settings
from source_inventory import InventoryError, verify_checkout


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


def _parked_fixture() -> HandoffStatus:
  return HandoffStatus(parked=True, runtime_stopped=True, observed_at=time.monotonic())


def run(root: Path) -> dict:
  if sys.platform != "linux" or Path("/AGNOS").exists() or platform.machine() != "x86_64":
    raise BenchError("the app exchange is for an off-device Linux x86 bench")
  root = root.resolve()
  with TemporaryDirectory(prefix="rp75-real-app-") as scratch:
    session = Path(scratch)
    bundles = {name: _stage(root / name, name, session / name) for name in REVISIONS}
    handoff = DirectoryHandoff.create(session, BASELINE, bundles, _parked_fixture)
    initialized_settings = set()

    def checked_boot(expected: str, controller: DirectoryHandoff, *, choose: bool) -> dict:
      def check(attempt: BootAttempt, lease: int) -> tuple[dict, list[str]]:
        if (attempt.build, attempt.revision) != (expected, REVISIONS[expected]):
          raise BenchError(f"wrong active application: expected {expected}, got {attempt.build} {attempt.revision}")
        phase = "resume" if expected in initialized_settings else "initialize"
        settings, directory_identity = run_settings(controller.active, expected, attempt.revision, lease, phase=phase)
        models = run_models(controller.active, attempt, lease, bundles[expected].files[RUNTIME_MANIFEST], session / "cache" / expected,
                            settings_identity=directory_identity)
        settings["model_smoke_settings_directory_verified"] = True
        return settings, models

      attempt, (settings, model_smoke) = controller.check_boot(check, build=expected if choose else None)
      initialized_settings.add(expected)
      return {"build": attempt.build, "revision": attempt.revision, "settings": settings, "model_smoke": model_smoke}

    selected = []
    for build in (BASELINE, "ody-test", BASELINE, "ody-next", BASELINE, "ody-test", "ody-next", "ody-test", BASELINE):
      selected.append(checked_boot(build, handoff, choose=True))

    interrupted = {}

    def interrupt_trial(attempt: BootAttempt, lease: int) -> None:
      settings, _ = run_settings(handoff.active, attempt.build, attempt.revision, lease, phase="unconfirmed")
      interrupted[attempt.build] = settings
      raise UnconfirmedTrial

    recovered = {}
    for candidate in ("ody-test", "ody-next"):
      try:
        handoff.check_boot(interrupt_trial, build=candidate)
      except UnconfirmedTrial:
        if candidate not in interrupted:
          raise BenchError(f"unexpected active build in unconfirmed trial for {candidate}") from None
      handoff = DirectoryHandoff(handoff.root, BASELINE, bundles, _parked_fixture)
      recovered[candidate] = {"unconfirmed_settings_write": interrupted[candidate], **checked_boot(BASELINE, handoff, choose=False)}

    for bundle in bundles.values():
      bundle.verify()
    return {"scope": "native x86 model smoke from exchanged scratch application directories",
            "selected": selected, "unconfirmed_trial_fallbacks": recovered,
            "regular_files_per_bundle": {name: len(bundle.files) for name, bundle in bundles.items()}}


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("root", type=Path, help="directory containing the three verified and built x86 worktrees")
  args = parser.parse_args()
  try:
    report = run(args.root)
  except (BenchError, InventoryError, OSError, subprocess.SubprocessError) as exc:
    parser.exit(1, f"App exchange bench failed: {exc}\n")
  print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
  main()
