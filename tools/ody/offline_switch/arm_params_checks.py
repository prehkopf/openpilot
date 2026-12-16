"""Exercise the staged native Params wrapper inside isolated AArch64 CPython."""

import json
import logging
import os
import platform
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest.mock import patch


RESULT_PREFIX = "RP75_ARM_PARAMS_RESULT "


class ScratchTestCase(unittest.TestCase):
  def setUp(self) -> None:
    base = Path(os.environ["PARAMS_ROOT"]).parent
    directory = self.enterContext(TemporaryDirectory(prefix="params-test-", dir=base))
    self.enterContext(patch.dict(os.environ, PARAMS_ROOT=directory))
    if setup := getattr(self, "setup_method", None):
      setup()


def main() -> None:
  stage = Path(sys.argv[1]).resolve()
  phase, version, default_timer, test_timer = sys.argv[2:]
  root = stage / "preferences"
  assert platform.machine() == "aarch64" and sys.version_info[:2] == (3, 12)
  assert Path(os.environ["PARAMS_ROOT"]) == root
  sys.path.insert(0, str(stage))

  # The native library retains its C++ logger. These adapters keep the Python
  # logger and test fixtures independent of the AGNOS hardware and manager.
  swaglog = ModuleType("openpilot.common.swaglog")
  swaglog.cloudlog = logging.getLogger("rp75-arm-params")
  sys.modules[swaglog.__name__] = swaglog
  fixture = ModuleType("openpilot.common.test")
  fixture.OpenpilotTestCase = ScratchTestCase
  sys.modules[fixture.__name__] = fixture

  from openpilot.common import params as native_params
  from openpilot.common.settings_profile import apply_settings_profile

  common = stage / "openpilot/common"
  assert Path(native_params.__file__).resolve() == common / "params.py"
  assert Path(native_params.lib._name).resolve() == common / "libparams_c.so"
  summary = {"phase": phase, "python": platform.python_version()}
  if phase == "initialize":
    tests = unittest.defaultTestLoader.loadTestsFromName("openpilot.common.tests.test_params")
    result = unittest.TextTestRunner().run(tests)
    if not result.wasSuccessful() or result.testsRun != 13 or result.skipped:
      raise SystemExit(1)
    summary["params_tests_passed"] = result.testsRun

  params = native_params.Params()
  assert Path(params.get_param_path()).resolve().parent == root
  if phase == "initialize":
    assert apply_settings_profile(params)
    assert params.get("MaxTimeOffroad", return_default=True) == int(default_timer)
    params.put("MaxTimeOffroad", int(test_timer), block=True)
    params.put_bool("IsOffroad", True, block=True)
  else:
    assert params.get_bool("IsOffroad")
    params.clear_all(native_params.ParamKeyFlag.CLEAR_ON_MANAGER_START)
    assert params.get("IsOffroad") is None
    assert not apply_settings_profile(params)
  assert params.get("SettingsProfileApplied") == version
  assert params.get("DynamicExperimentalControl") is True
  assert params.get("MaxTimeOffroad") == int(test_timer)
  assert (root / "d" / "MaxTimeOffroad").read_text() == test_timer
  summary["profile_and_timer_verified"] = True
  print(RESULT_PREFIX + json.dumps(summary), flush=True)


if __name__ == "__main__":
  main()
