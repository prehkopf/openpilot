"""Exercise exact RP-75 settings profiles with synthetic in-memory settings stores."""

import argparse
import json
import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from run_source_bench import BASELINE, REVISIONS
from source_inventory import InventoryError, _git


MARKER = "SettingsProfileApplied"
TIMER = "MaxTimeOffroad"
PERSONALITY = "LongitudinalPersonality"
DEC = "DynamicExperimentalControl"
BRANCH_KEYS = {
  "ChestnutRetry", "FactoryMode", "FirmStops", "OdyGentleSetSpeed", "OdysseyLearner", "OdysseyRdmOff", "PassHints", "PassHintsRight",
}
PROFILE_KEYS = {TIMER, PERSONALITY, DEC, "AlphaLongitudinalEnabled", "ExperimentalMode", "Mads", "DisableUpdates", "OnroadScreenOffBrightness"}
KEY_LINE = re.compile(r'^\s*\{"(\w+)", \{([^,]+), (\w+)(?:, "([^"]*)")?', re.M)
TYPES = {"BOOL": bool, "INT": int, "STRING": str}


def require(condition, message):
  if not condition:
    raise InventoryError(message)


@dataclass
class Build:
  name: str
  version: int
  startup_flags: set[str]
  keys: dict[str, tuple[set[str], str, str | None]]
  apply_profile: Callable


class MemoryParams:
  def __init__(self, build, values):
    self.build = build
    self.values = values

  def all_keys(self):
    return self.build.keys.keys()

  def get(self, key):
    return self.values.get(key)

  def put(self, key, value, *, block):
    if key not in self.build.keys or type(value) is not TYPES[self.build.keys[key][1]]:
      raise ValueError(f"settings probe rejected key {key}")
    self.values[key] = value

  def put_bool(self, key, value, *, block):
    self.put(key, value, block=block)


def load_build(root, name, revision):
  checkout = (root / name).resolve()
  top = Path(os.fsdecode(_git(checkout, "rev-parse", "--show-toplevel").strip())).resolve()
  require(top == checkout and _git(checkout, "rev-parse", "HEAD").decode().strip() == revision, f"{name}: wrong checkout")

  def exact_source(path):
    content = (checkout / path).read_bytes()
    require(content == _git(checkout, "show", f"{revision}:{path}"), f"{name}: changed {path}")
    return content.decode()

  profile = json.loads(exact_source("settings_profile.json"))
  require(set(profile["params"]) <= PROFILE_KEYS, f"{name}: unexpected profile keys")
  header = exact_source("openpilot/common/params_keys.h")
  keys = {
    key: (set(flags.split(" | ")), kind, default or None)
    for key, flags, kind, default in KEY_LINE.findall(header) if key in PROFILE_KEYS | BRANCH_KEYS | {MARKER}
  }
  require(set(profile["params"]) <= keys.keys(), f"{name}: profile uses an unavailable key")
  require(keys[TIMER][2] == "1800", f"{name}: unexpected source timer default")

  manager = exact_source("openpilot/system/manager/manager.py")
  startup_flags = set(re.findall(r"^  params\.clear_all\(ParamKeyFlag\.(\w+)\)$", manager, re.M))
  require(startup_flags and "params.get_default_value(k)" in manager and "apply_settings_profile(params)" in manager,
          f"{name}: unexpected settings startup")
  native_params = exact_source("openpilot/common/params.cc")
  require("it == keys.end() || (it->second.flags & key_flag)" in native_params, f"{name}: unexpected native key cleanup")

  profile_code = "openpilot/common/settings_profile.py"
  namespace = {"__file__": str(checkout / profile_code)}
  stubs = {
    "openpilot.common.basedir": SimpleNamespace(BASEDIR=str(checkout)),
    "openpilot.common.swaglog": SimpleNamespace(cloudlog=SimpleNamespace(warning=lambda message: None)),
  }
  with patch.dict(sys.modules, stubs):
    exec(compile(exact_source(profile_code), str(checkout / profile_code), "exec"), namespace)

  require(namespace["APPLIED_KEY"] == MARKER, f"{name}: unexpected settings profile marker")
  return Build(name, profile["version"], startup_flags, keys, namespace["apply_settings_profile"])


def boot(build, values):
  removed = sorted(key for key in values if key not in build.keys or build.keys[key][0] & build.startup_flags)
  for key in removed:
    del values[key]
  for key, (_, kind, default) in build.keys.items():
    if default is not None:
      values.setdefault(key, default == "1" if kind == "BOOL" else TYPES[kind](default))
  written = build.apply_profile(MemoryParams(build, values))
  require(values.get(MARKER) == str(build.version) and values.get(DEC) is True, f"{build.name}: profile did not establish DEC baseline")
  return {
    "build": build.name,
    "profile_version": build.version,
    "profile_writes": written,
    "removed_synthetic_keys": removed,
    "longitudinal_personality": values[PERSONALITY],
    "max_time_offroad_minutes": values[TIMER],
    "dec_enabled": values[DEC],
    "synthetic_branch_values": {key: values[key] for key in ("OdyGentleSetSpeed", "PassHints") if key in values},
  }


def run(root):
  builds = {name: load_build(root, name, revision) for name, revision in REVISIONS.items()}
  dev, test, next_build = (builds[name] for name in (BASELINE, "ody-test", "ody-next"))
  require([dev.version, test.version, next_build.version] == [2, 2, 1], "unexpected settings profile versions")
  require({"OdyGentleSetSpeed", "PassHints"} <= dev.keys.keys() and "OdyGentleSetSpeed" not in test.keys
          and "PassHints" in test.keys and "PassHints" not in next_build.keys, "unexpected branch-specific settings")
  shared = {}
  shared_boots = [boot(dev, shared)]
  shared.update({PERSONALITY: 2, TIMER: 135, "OdyGentleSetSpeed": True, "PassHints": 2})
  shared_boots += [boot(build, shared) for build in (test, next_build, dev)]
  observed = [(entry["profile_version"], entry["longitudinal_personality"], entry["max_time_offroad_minutes"]) for entry in shared_boots]
  require(observed == [(2, 0, 60), (2, 2, 135), (1, 0, 135), (2, 0, 60)], "unexpected shared settings outcome")
  require(not shared_boots[1]["profile_writes"] and "OdyGentleSetSpeed" in shared_boots[1]["removed_synthetic_keys"]
          and "PassHints" in shared_boots[2]["removed_synthetic_keys"] and shared["OdyGentleSetSpeed"] is False
          and shared["PassHints"] == 1, "shared settings did not demonstrate loss of branch-specific overrides")

  stores = {name: {} for name in builds}
  fresh = {name: boot(build, stores[name]) for name, build in builds.items()}
  require([entry["max_time_offroad_minutes"] for entry in fresh.values()] == [60, 60, 1800], "unexpected fresh timers")
  stores[dev.name].update({PERSONALITY: 2, TIMER: 90, "OdyGentleSetSpeed": True})
  stores[test.name].update({PERSONALITY: 1, TIMER: 120, "PassHints": 2})
  stores[next_build.name].update({PERSONALITY: 2, TIMER: 45})
  expected = {name: store.copy() for name, store in stores.items()}
  isolated_boots = [boot(build, stores[build.name]) for build in (dev, test, next_build, dev, next_build, test)]
  require(stores == expected and all(not entry["profile_writes"] and not entry["removed_synthetic_keys"] for entry in isolated_boots),
          "isolated settings did not preserve intentional values")
  unavailable = {name: sorted(BRANCH_KEYS - build.keys.keys()) for name, build in builds.items()}
  require(all(not (stores[name].keys() & set(unavailable[name])) for name in builds), "isolated store contains an unavailable key")
  return {
    "scope": "exact Python profiles with modeled startup cleanup and literal defaults for synthetic settings keys",
    "revisions": REVISIONS,
    "shared_boots": shared_boots,
    "fresh_store_timers_minutes": {name: entry["max_time_offroad_minutes"] for name, entry in fresh.items()},
    "isolated_boots": isolated_boots,
    "unavailable_settings": unavailable,
  }


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("root", type=Path, help="directory containing the three exact release worktrees")
  args = parser.parse_args()
  try:
    report = run(args.root)
  except (OSError, KeyError, ValueError) as exc:
    parser.exit(1, f"Settings preflight failed: {exc}\n")
  print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
  main()
