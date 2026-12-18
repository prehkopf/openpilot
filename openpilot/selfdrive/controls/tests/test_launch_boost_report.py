"""The drive report's green-light ask must be exactly what GreenLightLaunch.update returns."""
import importlib.util
from pathlib import Path

import numpy as np

from openpilot.selfdrive.controls.lib.launch_boost import GreenLightLaunch
from openpilot.selfdrive.modeld.constants import ModelConstants

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "tools/ody/drive_report/stop_launch_report.py").exists())
_spec = importlib.util.spec_from_file_location("stop_launch_report", ROOT / "tools/ody/drive_report/stop_launch_report.py")
slr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(slr)

T = np.array(ModelConstants.T_IDXS)


def plan(creep_s=1.0, accel=1.0):
  """Model plan that creeps (stays still) for creep_s, then accelerates at `accel`."""
  v = np.clip((T - creep_s) * accel, 0.0, None)
  a = np.where(T >= creep_s, accel, 0.0)
  return v.tolist(), a.tolist()


def test_report_ask_matches_green_light_launch():
  v, a = plan()
  frames = [(True, 0.0, True, 0.1, False, v, a), (False, 0.3, True, 0.2, False, v, a)]
  g = GreenLightLaunch()
  expected = []
  for f in frames:
    ask = g.update(*f, slr.ACTION_T)
    expected.append((ask, g.active))
  got = slr.green_light_accel(frames)
  assert got == expected
  assert got[1][1]
  assert got[1][0] > 0.2


def test_report_keeps_one_launch_across_frames():
  v, a = plan()
  frames = [(True, 0.0, True, 0.1, False, v, a), (False, 2.5, True, 0.2, False, v, a), (False, 0.5, True, 0.2, False, v, a)]
  assert slr.green_light_accel(frames)[-1] == (0.2, False)


def test_report_has_no_launch_constants():
  assert not [n for n in vars(slr) if n.startswith("LAUNCH_")]
  assert slr.ACTION_T == 0.55
