"""Exercise offline selection against verified source trees and real bench firmware builds."""

import argparse
import hashlib
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from bench import AGNOS_MANIFEST, PANDA_APP, PANDA_BOOTSTUB, BenchError, BenchSelector, Bundle
from source_inventory import InventoryError, verify_checkout


BASELINE = "ody-dev"
REVISIONS = {
  BASELINE: "a8522a1463ddb8236a3ca867e056b7043fd79e31",
  "ody-test": "d25ed6c5947ab2881e14eede1e9e0228c7180124",
  "ody-next": "5fcbf52db3f4962ec7ae6a04702169a00d00692b",
}
PLATFORM_FILES = {
  AGNOS_MANIFEST: "openpilot/common/hardware/comma/agnos.json",
  PANDA_APP: "panda/board/obj/panda_h7.bin.signed",
  PANDA_BOOTSTUB: "panda/board/obj/bootstub.panda_h7.bin",
}


def _source_bundle(checkout: Path, output: Path, revision: str) -> tuple[Bundle, dict]:
  report = verify_checkout(checkout, revision)
  (output / "platform").mkdir(parents=True)
  for name, source in PLATFORM_FILES.items():
    shutil.copyfile(checkout / source, output / name)
  (output / "source.json").write_text(json.dumps(report, sort_keys=True), encoding="utf-8")
  hashes = {}
  for name in (*PLATFORM_FILES, "source.json"):
    with (output / name).open("rb") as stream:
      hashes[name] = hashlib.file_digest(stream, "sha256").hexdigest()
  return Bundle(output, revision, hashes), report


def run(root: Path) -> dict:
  with TemporaryDirectory(prefix="rp75-source-bench-") as scratch:
    session = Path(scratch)
    state = session / "state"
    state.mkdir()
    bundles, inventories = {}, {}
    for name, revision in REVISIONS.items():
      bundles[name], inventories[name] = _source_bundle(root / name, session / name, revision)

    def activate(name: str) -> dict:
      selector = BenchSelector(state, BASELINE, bundles)
      selector.choose(name)
      attempt = selector.begin_boot()
      if (attempt.build, attempt.revision) != (name, REVISIONS[name]):
        raise BenchError(f"wrong source handoff for {name}: {attempt.build} {attempt.revision}")
      # Source preflight is the acknowledgement boundary in this bench. No manager is started.
      verify_checkout(root / attempt.build, attempt.revision)
      selector.confirm_boot(attempt)
      return {"build": attempt.build, "revision": attempt.revision}

    handoffs = [activate(name) for name in (BASELINE, "ody-test", BASELINE, "ody-next", BASELINE, "ody-test", "ody-next", "ody-test", BASELINE)]
    fallbacks = {}
    for failed in ("ody-test", "ody-next"):
      selector = BenchSelector(state, BASELINE, bundles)
      selector.choose(failed)
      abandoned = selector.begin_boot()
      if abandoned.build != failed:
        raise BenchError(f"did not start the intended unconfirmed trial: {failed}")
      reopened = BenchSelector(state, BASELINE, bundles)
      recovered = reopened.begin_boot()
      if (recovered.build, recovered.revision) != (BASELINE, REVISIONS[BASELINE]):
        raise BenchError(f"unconfirmed {failed} did not return to the baseline")
      verify_checkout(root / recovered.build, recovered.revision)
      reopened.confirm_boot(recovered)
      fallbacks[failed] = recovered.revision

    return {
      "scope": "offline source preflight with bench firmware artifacts",
      "inventories": inventories,
      "platform_sha256": {name: bundles[BASELINE].files[name] for name in PLATFORM_FILES},
      "handoffs": handoffs,
      "unconfirmed_trial_fallbacks": fallbacks,
    }


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("root", type=Path, help="directory containing the three exact hydrated worktrees")
  args = parser.parse_args()
  try:
    report = run(args.root)
  except (InventoryError, BenchError, OSError) as exc:
    parser.exit(1, f"Source selection bench failed: {exc}\n")
  print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
  main()
