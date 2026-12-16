"""Check synthetic settings with the selected app's native Params library."""

import json
import os
import platform
import re
import subprocess
import sys
from pathlib import Path
from typing import Literal

from bench import BenchError
from bench_lifecycle import RUNTIME_MANIFEST, SettingsStore, StoreIdentity
from settings_preflight import DEC, MARKER, PERSONALITY, TIMER


Phase = Literal["initialize", "resume", "unconfirmed"]
FIXTURES = {
  "ody-dev": ("2", 60, {PERSONALITY: 2, TIMER: 90, "OdyGentleSetSpeed": True, "PassHints": 3}),
  "ody-test": ("2", 60, {PERSONALITY: 1, TIMER: 120, "PassHints": 2}),
  "ody-next": ("1", 1800, {PERSONALITY: 2, TIMER: 45}),
}
BRANCH_KEYS = {"OdyGentleSetSpeed", "PassHints"}
TRANSIENT = "IsOffroad"
BRIGHTNESS = "OnroadScreenOffBrightness"
BRIGHTNESS_TIMER = "OnroadScreenOffTimer"


def _require(condition: bool, message: str) -> None:
  if not condition:
    raise BenchError(message)


def scratch_store(active: Path, build: str) -> SettingsStore:
  session = active.parent.parent
  _require(sys.platform == "linux" and platform.machine() == "x86_64" and not Path("/AGNOS").exists(),
           "native settings check requires an off-device Linux x86 bench")
  _require(active.name == "active" and active.resolve() == active
           and active.parent.name.startswith(("rp75-handoff-", "rp75-updater-portable-"))
           and session.name.startswith("rp75-real-app-") and session.stat().st_mode & 0o077 == 0
           and active.parent.stat().st_mode & 0o077 == 0, "native settings check requires a private runtime scratch directory")
  store = SettingsStore.for_build(active, build)
  _require(build in FIXTURES and store.root.resolve() == store.root, "invalid synthetic settings store")
  return store


def run_settings(active: Path, build: str, revision: str, lease: int, *, phase: Phase) -> tuple[dict, StoreIdentity]:
  store = scratch_store(active, build)
  imports = (active, active / "opendbc_repo", active / "msgq_repo")
  env = dict(os.environ, **store.environment(), PYTHONPATH=os.pathsep.join(map(str, imports)))
  result = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), build, revision, phase],
                          cwd=active, env=env, capture_output=True, check=False, pass_fds=(lease,), timeout=30)
  if result.returncode:
    raise BenchError(f"native settings check failed for {build} ({result.returncode})\n{result.stderr.decode(errors='replace')[-4096:]}")
  report = json.loads(result.stdout)
  settings_identity = store.identity()
  _require(isinstance(report, dict) and report.pop("settings_directory", None) == list(settings_identity),
           "native settings report does not match the selected settings directory")
  _require(report == {"build": build, "revision": revision, "phase": phase, "native_settings_verified": True},
           "native settings report does not match the active profile and phase")
  return report, settings_identity


def _child(build: str, revision: str, phase: Phase) -> dict:
  _require(phase in ("initialize", "resume", "unconfirmed"), "unknown native settings phase")
  active = Path.cwd()
  store = scratch_store(active, build)
  _require(all(os.environ.get(name) == value for name, value in store.environment().items()), "settings environment is outside scratch")
  manifest = json.loads((active / RUNTIME_MANIFEST).read_bytes())
  _require((manifest["build"], manifest["revision"]) == (build, revision), "settings child opened the wrong active app")
  initialize = phase == "initialize"
  _require(initialize == (not store.root.exists()), "settings store was missing or initialized in the wrong phase")

  from openpilot.common import params as params_module, settings_profile
  from openpilot.common.swaglog import cloudlog, ipchandler

  # Keep the settings child independent of the logging daemon.
  cloudlog.removeHandler(ipchandler)
  ipchandler.close()
  from openpilot.sunnypilot.system.params_migration import run_migration

  for module in (params_module, settings_profile):
    _require(Path(module.__file__).resolve().is_relative_to(active), "settings module was loaded outside the active app")
  params = params_module.Params()
  visible = Path(params.get_param_path())
  _require(visible == store.visible, "native Params did not open this build's scratch store")
  settings_identity = store.identity()
  version, default_timer, preferences = FIXTURES[build]
  available = {key.decode() for key in params.all_keys()}
  _require(available & BRANCH_KEYS == preferences.keys() & BRANCH_KEYS, "native library exposed the wrong branch-specific settings")
  expected = {MARKER: version, DEC: True, **preferences}

  if initialize:
    params.put(BRIGHTNESS, 3, block=True)
    params.put(BRIGHTNESS_TIMER, 999, block=True)
  else:
    _require(all(params.get(key) == value for key, value in expected.items()), "saved preferences did not persist to the next process")
  params.put_bool(TRANSIENT, True, block=True)
  _require(params.get(TRANSIENT) is True, "transient fixture failed to write")

  manager = (active / "openpilot/system/manager/manager.py").read_text()
  flags = re.findall(r"^  params\.clear_all\(ParamKeyFlag\.(\w+)\)$", manager, re.M)
  _require("CLEAR_ON_MANAGER_START" in flags, "active manager startup flags changed")
  for flag in flags:
    params.clear_all(getattr(params_module.ParamKeyFlag, flag))
  _require(params.get(TRANSIENT) is None, "native manager-start clears did not remove the transient fixture")
  brightness_before = (params.get(BRIGHTNESS), params.get(BRIGHTNESS_TIMER))
  run_migration(params)
  _require((params.get(BRIGHTNESS), params.get(BRIGHTNESS_TIMER)) == ((4, 15) if initialize else brightness_before),
           "settings migration did not produce the expected values on initialization or reopen")
  for key in available:
    default = params.get_default_value(key)
    if default is not None and params.get(key) is None:
      params.put(key, default, block=True)
  written = settings_profile.apply_settings_profile(params)
  _require(bool(written) == initialize, "settings profile applied in the wrong phase")
  if initialize:
    _require(params.get(TIMER) == default_timer, "unexpected fresh profile offroad timer")
    for key, value in preferences.items():
      params.put(key, value, block=True)
  if phase == "unconfirmed":
    expected[TIMER] += 1
    params.put(TIMER, expected[TIMER], block=True)
  _require(all(params.get(key) == value for key, value in expected.items()), "startup did not preserve the intended synthetic settings")
  _require((visible / TIMER).read_bytes() == str(expected[TIMER]).encode(), "fixed-name timer file disagrees with native Params")
  _require(store.identity() == settings_identity, "selected settings directory changed during the native check")
  return {"build": build, "revision": revision, "phase": phase, "native_settings_verified": True, "settings_directory": settings_identity}


if __name__ == "__main__":
  print(json.dumps(_child(sys.argv[1], sys.argv[2], sys.argv[3])))
