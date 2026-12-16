import contextlib
import importlib.util
import io
import math
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "drive_report"))
import turn_intent_report as tir

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "tools" / "ody" / "drive_report" / "turn_intent_report.py"
DESIRE_HELPER = ROOT / "openpilot" / "selfdrive" / "controls" / "lib" / "desire_helper.py"
DT = 0.05  # DT_MDL


def module(name, **attrs):
  m = types.ModuleType(name)
  m.__path__ = []
  m.__dict__.update(attrs)
  return m


class Enum:
  def __init__(self, *names):
    for i, n in enumerate(names):
      setattr(self, n, i)


class StubALC:
  """AutoLaneChangeController in nudge mode (the shipped default): never starts by itself."""
  def __init__(self, dh):
    self.lane_change_set_timer = 0
    self.auto_lane_change_allowed = False

  def update_params(self):
    pass

  def update_lane_change(self, blindspot_detected, brake_pressed):
    pass

  def update_state(self):
    pass


class StubTurnController:
  def __init__(self, dh):
    pass

  def update_params(self):
    pass

  def update_lane_turn(self, **kw):
    pass

  def get_turn_direction(self):
    return 0


def load_desire_helper():
  """The shipped desire_helper.py, run for real, with only its imports replaced (no built tree, no params library)."""
  log = types.SimpleNamespace(
    LaneChangeState=Enum("off", "preLaneChange", "laneChangeStarting", "laneChangeFinishing"),
    LaneChangeDirection=Enum("none", "left", "right"),
    Desire=Enum("none", "turnLeft", "turnRight", "laneChangeLeft", "laneChangeRight"))
  custom = types.SimpleNamespace(ModelDataV2SP=types.SimpleNamespace(TurnDirection=Enum("none", "turnLeft", "turnRight")))
  stubs = {
    "openpilot": module("openpilot"),
    "openpilot.cereal": module("openpilot.cereal", log=log, custom=custom),
    "openpilot.common": module("openpilot.common"),
    "openpilot.common.constants": module("openpilot.common.constants", CV=types.SimpleNamespace(MPH_TO_MS=0.44704)),
    "openpilot.common.realtime": module("openpilot.common.realtime", DT_MDL=DT),
    "openpilot.sunnypilot": module("openpilot.sunnypilot"),
    "openpilot.sunnypilot.selfdrive": module("openpilot.sunnypilot.selfdrive"),
    "openpilot.sunnypilot.selfdrive.controls": module("openpilot.sunnypilot.selfdrive.controls"),
    "openpilot.sunnypilot.selfdrive.controls.lib": module("openpilot.sunnypilot.selfdrive.controls.lib"),
    "openpilot.sunnypilot.selfdrive.controls.lib.auto_lane_change": module(
      "auto_lane_change", AutoLaneChangeController=StubALC, AutoLaneChangeMode=types.SimpleNamespace(OFF=-1, NUDGE=0)),
    "openpilot.sunnypilot.selfdrive.controls.lib.lane_turn_desire": module("lane_turn_desire", LaneTurnController=StubTurnController),
  }
  spec = importlib.util.spec_from_file_location("desire_helper_shipped", DESIRE_HELPER)
  mod = importlib.util.module_from_spec(spec)
  with mock.patch.dict(sys.modules, stubs):
    spec.loader.exec_module(mod)
  return mod


def scenario(dur, t0=0.0, v=12.0, brake=None, blinker=None, torque=None, prob=None, yaw=None):
  """Frames every DT for dur s. Each of brake/blinker/torque/prob/yaw is (start, end, value) windows in s since the scenario start."""
  def at(windows, t, default):
    for a, b, val in windows or ():
      if a <= t < b:
        return val
    return default
  out = []
  for k in range(round(dur / DT)):
    t = k * DT
    side, tq = at(blinker, t, None), at(torque, t, 0.0)
    out.append(tir.Frame(t0 + t, v, at(brake, t, False), side == "left", side == "right", tq != 0.0, tq, False, False, True,
                         at(prob, t, 0.0), at(yaw, t, 0.0)))
  return out


def chain(*parts):
  """Scenarios one after the other: each one's times start where the last ended."""
  out, t0 = [], 0.0
  for dur, kw in parts:
    out += scenario(dur, t0=t0, **kw)
    t0 += dur
  return out


# 12 m/s (27 mph) with a left blinker, braking for the stop sign, steering in on the nudge and turning 90 degrees (yaw rate z is down)
TURN = (14, {"brake": [(1.0, 4.0, True)], "blinker": [(3.0, 12.0, "left")], "torque": [(3.5, 4.5, 1.0)], "prob": [(3.5, 5.0, 0.5)],
             "yaw": [(3.5, 9.5, -0.2618)]})
# 30 m/s (67 mph), no braking, blinker and a nudge, about 3 degrees of heading change
HIGHWAY = (8, {"v": 30.0, "blinker": [(1.0, 5.0, "left")], "torque": [(1.5, 2.0, 1.0)], "prob": [(1.5, 3.5, 0.5)], "yaw": [(1.5, 6.5, -0.01)]})
STRAIGHT = (5, {})


class TestShippedDesireHelper(unittest.TestCase):
  """The tool driving the real desire_helper.py (imports stubbed). If the shipped logic changes, this is what re-scores it."""

  @classmethod
  def setUpClass(cls):
    cls.dh = load_desire_helper()
    cls.make = staticmethod(lambda window: tir.helper_for(cls.dh, window))

  def starts(self, frames):
    return tir.run_starts(frames, self.make, None), tir.run_starts(frames, self.make, 0.0)

  def test_turn_starts_only_without_the_brake_window(self):
    frames = chain(TURN)
    shipped, zero = self.starts(frames)
    self.assertEqual(shipped, [])
    self.assertEqual(frames[zero[0]].t, 3.5)
    evs = tir.events(frames, shipped, zero)
    self.assertEqual(len(evs), 1)
    e = evs[0]
    self.assertEqual((e.kind, e.started_by, e.braked), ("turn", "window-0 only", True))
    self.assertAlmostEqual(e.t, 3.5)
    self.assertAlmostEqual(e.mph, 12.0 * 2.237)
    self.assertAlmostEqual(abs(e.heading_deg), 90.0, delta=1.0)

  def test_highway_nudge_starts_in_both(self):
    frames = chain(HIGHWAY)
    shipped, zero = self.starts(frames)
    self.assertEqual(shipped, zero)
    self.assertEqual(len(shipped), 1)
    e = tir.events(frames, shipped, zero)[0]
    self.assertEqual((e.kind, e.started_by, e.braked), ("lane change", "both", False))
    self.assertLess(abs(e.heading_deg), 5.0)

  def test_one_drive_with_both(self):
    frames = chain(HIGHWAY, STRAIGHT, TURN, STRAIGHT)
    evs = tir.events(frames, *self.starts(frames))
    self.assertEqual([(e.kind, e.started_by) for e in evs], [("lane change", "both"), ("turn", "window-0 only")])
    s = tir.summarize(evs)
    self.assertEqual(s["turn"], {"total": 1, "shipped": 0, "window-0": 1})
    self.assertEqual(s["lane change"], {"total": 1, "shipped": 1, "window-0": 1})
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
      tir.print_events(evs)
      tir.print_summary(evs)
    text = out.getvalue()
    self.assertIn("shipped blocked 1", text)
    self.assertIn("shipped kept 1 of 1", text)
    self.assertIn("window-0 only", text)

  def test_window_is_restored_and_runs_do_not_leak(self):
    shipped = self.dh.TURN_INTENT_BRAKE_WINDOW
    with self.make(0.0) as step:
      self.assertEqual(self.dh.TURN_INTENT_BRAKE_WINDOW, 0.0)
      step(chain(HIGHWAY)[0])
    self.assertEqual(self.dh.TURN_INTENT_BRAKE_WINDOW, shipped)
    with self.assertRaises(RuntimeError), self.make(0.0):
      raise RuntimeError
    self.assertEqual(self.dh.TURN_INTENT_BRAKE_WINDOW, shipped)
    # the shipped run after the window-0 run is still the shipped behaviour
    frames = chain(TURN)
    self.assertTrue(tir.run_starts(frames, self.make, 0.0))
    self.assertEqual(tir.run_starts(frames, self.make, None), [])


class TestAnalysis(unittest.TestCase):
  def test_episodes_and_pairing(self):
    # two blinker episodes (left, then right straight after): a start in each run in the first, one run only in the second
    frames = chain((10, {"blinker": [(1.0, 4.0, "left"), (4.0, 6.0, "right")]}))
    ep = tir.blinker_episodes(frames)
    self.assertEqual({ep[i] for i in range(len(frames)) if 1.0 <= frames[i].t < 4.0}, {20})
    self.assertEqual({ep[i] for i in range(len(frames)) if 4.0 <= frames[i].t < 6.0}, {80})
    self.assertEqual({ep[i] for i in range(len(frames)) if frames[i].t < 1.0 or frames[i].t >= 6.0}, {None})
    evs = tir.events(frames, shipped=[40, 50], zero=[30, 100])
    self.assertEqual([(e.t, e.started_by) for e in evs], [(1.5, "both"), (5.0, "window-0 only")])
    self.assertEqual(tir.events(frames, shipped=[90], zero=[])[0].started_by, "shipped only")
    self.assertEqual(tir.events(frames, shipped=[], zero=[]), [])

  def test_braked_before_looks_back_two_seconds(self):
    frames = chain((10, {"brake": [(2.0, 2.5, True)]}))

    def at(t):
      return round(t / DT)
    self.assertTrue(tir.braked_before(frames, at(4.4)))
    self.assertFalse(tir.braked_before(frames, at(4.6)))
    self.assertFalse(tir.braked_before(frames, at(1.9)))
    self.assertTrue(tir.braked_before(frames, at(2.2)))

  def test_heading_change_sums_the_window_only(self):
    frames = chain((20, {"yaw": [(0.0, 4.0, 0.1), (4.0, 20.0, 0.5)]}))
    self.assertAlmostEqual(tir.heading_change(frames, 0, window=4.01), math.degrees(0.4), places=3)
    self.assertAlmostEqual(tir.heading_change(frames, 0, window=tir.HEADING_WINDOW + 0.01), math.degrees(0.4 + 0.5 * 4.0), places=3)
    # route ending inside the window: what there is
    self.assertAlmostEqual(tir.heading_change(frames, len(frames) - 21), math.degrees(0.5 * 1.0), places=3)
    frames[10] = frames[10]._replace(yaw_rate=None)
    self.assertIsNone(tir.heading_change(frames, 0))

  def test_heading_skips_a_gap_in_the_log(self):
    frames = scenario(2, yaw=[(0, 2, 1.0)]) + scenario(2, t0=60.0, yaw=[(0, 2, 1.0)])
    # 39 steps in each block; the step across the 58 s hole adds nothing
    self.assertAlmostEqual(tir.heading_change(frames, 0, window=100.0), math.degrees(78 * DT), places=3)

  def test_classifier_threshold(self):
    self.assertEqual(tir.kind_of(tir.TURN_HEADING_DEG), "turn")
    self.assertEqual(tir.kind_of(-tir.TURN_HEADING_DEG), "turn")
    self.assertEqual(tir.kind_of(tir.TURN_HEADING_DEG - 0.1), "lane change")
    self.assertEqual(tir.kind_of(None), "unknown")

  def test_lane_change_mode(self):
    self.assertEqual(tir.lane_change_mode({"AutoLaneChangeTimer": b"-1"}), -1)
    self.assertEqual(tir.lane_change_mode({"AutoLaneChangeTimer": b"3"}), 3)
    self.assertEqual(tir.lane_change_mode({}), tir.DEFAULT_MODE)
    self.assertEqual(tir.lane_change_mode({"AutoLaneChangeTimer": b"x"}), tir.DEFAULT_MODE)

  def test_run_starts_counts_rising_edges(self):
    frames = chain((3, {}))
    seq = iter([False, True, True, False, True] + [False] * 100)

    @contextlib.contextmanager
    def fake(window):
      yield lambda f: next(seq)
    self.assertEqual(tir.run_starts(frames, fake, None), [1, 4])

  def test_cli_needs_a_route(self):
    r = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True)
    self.assertEqual(r.returncode, 2)
    self.assertIn("route_prefix", r.stderr)


if __name__ == "__main__":
  unittest.main()
