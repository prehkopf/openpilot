import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "drive_report"))
import turn_intent_report as tir

ROOT = Path(__file__).resolve().parents[3]
DT = tir.DT
SKIP_WIN = unittest.skipIf(sys.platform == "win32", "needs the Linux build (libparams_c)")


def mk(n, t0, mph, **kw):
  d = {"left": False, "right": False, "brake": False, "steer_pressed": False, "steer_torque": 0.0, "left_bsm": False,
       "right_bsm": False, "lat_active": True, "lc_prob": 1.0, "left_edge": False, "right_edge": False, "yaw": 0.0}
  d.update(kw)
  return [tir.Frame(t0 + i * DT, mph / tir.MPH, **d) for i in range(n)]


def seq(mph, parts):
  out = []
  for secs, kw in parts:
    out += mk(round(secs / DT), (out[-1].t + DT) if out else 100.0, mph, **kw)
  return out


class TestTurnIntentReport(unittest.TestCase):
  @SKIP_WIN
  def test_turn_starts_only_without_window(self):
    frames = seq(25, [(1.0, {}), (1.5, {"left": True, "brake": True}),
                      (1.0, {"left": True, "brake": True, "steer_pressed": True, "steer_torque": 200.0}), (6.0, {"yaw": 0.3})])
    shipped, zero = tir.simulate_route(frames, {"AutoLaneChangeTimer": b"0"})
    self.assertEqual(shipped, [])
    self.assertEqual(len(zero), 1)
    ev = tir.merge_starts(frames, shipped, zero)
    self.assertEqual(len(ev), 1)
    self.assertEqual(ev[0]["run"], "window 0")
    self.assertTrue(ev[0]["braked"])
    self.assertEqual(tir.classify(ev[0], tir.TURN_DEG), "turn")

  @SKIP_WIN
  def test_highway_lane_change_starts_in_both(self):
    frames = seq(65, [(1.0, {}), (0.5, {"left": True}), (0.3, {"left": True, "steer_pressed": True, "steer_torque": 200.0}), (8.0, {})])
    shipped, zero = tir.simulate_route(frames, {"AutoLaneChangeTimer": b"0"})
    self.assertEqual(len(shipped), 1)
    self.assertEqual(len(zero), 1)
    ev = tir.merge_starts(frames, shipped, zero)
    self.assertEqual(len(ev), 1)
    self.assertEqual(ev[0]["run"], "both")
    self.assertFalse(ev[0]["braked"])
    self.assertEqual(tir.classify(ev[0], tir.TURN_DEG), "lane change")

  def test_braked_and_heading(self):
    frames = mk(100, 0.0, 30)
    i = 60  # t = 3.0
    on = frames[:]
    on[20] = on[20]._replace(brake=True)  # exactly 2.0 s before
    self.assertTrue(tir.braked_before(on, i))
    off = frames[:]
    off[19] = off[19]._replace(brake=True)  # 2.05 s before
    self.assertFalse(tir.braked_before(off, i))
    self.assertAlmostEqual(tir.heading_deg(mk(200, 0.0, 30, yaw=0.2), 0), 91.7, places=0)
    self.assertIsNone(tir.heading_deg(mk(200, 0.0, 30, yaw=None), 0))

  def test_classify_and_summarize(self):
    def ev(h, run):
      return {"t": 0.0, "mph": 30.0, "braked": False, "heading": h, "run": run}
    self.assertEqual(tir.classify(ev(None, "both")), "unknown")
    self.assertEqual(tir.classify(ev(45.0, "both")), "turn")
    self.assertEqual(tir.classify(ev(44.9, "both")), "lane change")
    s = tir.summarize([ev(90.0, "both"), ev(5.0, "both"), ev(90.0, "window 0"), ev(None, "shipped")])
    self.assertEqual(s["shipped"], {"turn": 1, "lane change": 1, "unknown": 1})
    self.assertEqual(s["window 0"], {"turn": 2, "lane change": 1, "unknown": 0})

  def test_format_report(self):
    events = [{"t": 75.0, "mph": 30.0, "braked": True, "heading": 90.0, "run": "window 0"},
              {"t": 80.0, "mph": 60.0, "braked": False, "heading": None, "run": "both"}]
    lines = tir.format_report("r1", "0", events, 45.0)
    self.assertTrue(all(isinstance(x, str) for x in lines))
    self.assertTrue(any("window 0" in x for x in lines))

  def test_docs(self):
    self.assertIn("drive_report/turn_intent_report.py", (ROOT / "tools/ody/README.md").read_text())


if __name__ == "__main__":
  unittest.main()
