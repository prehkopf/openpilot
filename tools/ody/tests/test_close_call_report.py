import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "drive_report"))
import close_call_report

ROOT = Path(__file__).resolve().parents[3]
DT = close_call_report.DT
GAP = close_call_report.GAP


def mk(t, d=50.0, vrel=-20.0, v=25.0, lead=True, a_ego=0.0, brake=False, long=True, a_cmd=0.0, a_target=0.0, fcw=False, route="r1"):
  return close_call_report.Row(route, t, lead, d, vrel, v, a_ego, brake, long, a_cmd, a_target, fcw)  # defaults: TTC 2.5 s at 25 m/s


def run(n, t0=0.0, **kw):
  return [mk(t0 + i * DT, **kw) for i in range(n)]


def episodes(rows):
  return close_call_report.summarize(rows)["episodes"]


class TestCloseCallReport(unittest.TestCase):
  def test_empty(self):
    s = close_call_report.summarize([])
    self.assertEqual(list(s["bands"]), ["<34 mph", "34-55", ">55 mph"])
    for b in s["bands"].values():
      self.assertEqual(b, {"minutes": 0.0, "long_minutes": 0.0, "episodes": 0, "seconds": 0.0, "min_ttc": None, "long_active": 0, "fcw": 0, "braked": 0})
    self.assertEqual(s["episodes"], [])

  def test_no_lead(self):
    self.assertEqual(episodes(run(5, lead=False)), [])

  def test_opening_gap(self):
    self.assertEqual(episodes(run(5, vrel=5.0)), [])
    self.assertEqual(episodes(run(5, vrel=0.0)), [])

  def test_slow_closing_above_3_s(self):
    self.assertEqual(episodes(run(5, d=60.0, vrel=-5.0)), [])  # TTC 12 s
    self.assertEqual(episodes(run(5, d=60.0, vrel=-20.0)), [])  # TTC exactly 3 s is not below 3 s
    self.assertEqual(len(episodes(run(5, d=59.9, vrel=-20.0))), 1)

  def test_slow_ego(self):
    self.assertEqual(episodes(run(5, v=2.0, d=5.0, vrel=-5.0)), [])  # 2 m/s is not above 2 m/s
    self.assertEqual(len(episodes(run(5, v=2.1, d=5.0, vrel=-5.0))), 1)

  def test_episode_edges(self):
    self.assertEqual(len(episodes(run(1))), 1)
    self.assertEqual(len(episodes(run(3) + run(3, t0=1.0, lead=False) + run(3, t0=2.0))), 2)
    # a time step of exactly 0.2 s stays one episode, more than 0.2 s splits it
    self.assertEqual(len(episodes([mk(0.0), mk(0.2)])), 1)
    self.assertEqual(len(episodes([mk(0.0), mk(0.25)])), 2)
    # a route change ends it even with no time gap
    self.assertEqual(len(episodes([mk(0.0), mk(0.05), mk(0.1, route="r2"), mk(0.15, route="r2")])), 2)

  def test_flicker_is_bridged(self):
    # one frame of radar noise (vRel >= 0) or a TTC blip inside a closing run is not the end of the close call
    for blip in (mk(1.0, vrel=0.1), mk(1.0, vrel=5.0), mk(1.0, d=100.0), mk(1.0, lead=False)):
      rows = run(20) + [blip] + run(20, t0=1.05)
      (e,) = episodes(rows)
      self.assertAlmostEqual(e["duration_s"], 2.0)  # first to last qualifying frame
      self.assertAlmostEqual(e["min_ttc"], 2.5)  # the blip frame is not read for TTC
      s = close_call_report.summarize(rows)["bands"][">55 mph"]
      self.assertEqual(s["episodes"], 1)
    # and the timers are not reset: asked after / brake after count from the first frame
    rows = run(10, a_cmd=0.0) + [mk(0.5, vrel=0.1)] + run(10, t0=0.55, a_cmd=-2.0, brake=True)
    (e,) = episodes(rows)
    self.assertAlmostEqual(e["a_cmd_after_s"], 0.55)
    self.assertAlmostEqual(e["brake_after_s"], 0.55)

  def test_gap_up_to_merge_gap_is_bridged_longer_splits(self):
    def with_gap(n):  # n non-qualifying frames between two qualifying runs at 20 Hz
      return run(5) + run(n, t0=5 * DT, vrel=0.0) + run(5, t0=(5 + n) * DT)

    self.assertEqual(len(episodes(with_gap(1))), 1)
    self.assertEqual(len(episodes(with_gap(4))), 1)  # 0.25 s from the last qualifying frame to the next
    self.assertEqual(len(episodes(with_gap(7))), 2)  # 0.40 s
    self.assertEqual(len(episodes(with_gap(40))), 2)
    self.assertEqual(len(episodes([mk(0.0), mk(0.1, vrel=0.0), mk(0.3)])), 1)  # exactly MERGE_GAP_S is still bridged
    # the end of an episode is its last qualifying frame, not the trailing non-qualifying ones
    (e, _) = episodes(with_gap(7))
    self.assertAlmostEqual(e["duration_s"], 4 * DT)

  def test_bridging_stops_at_time_gap_and_route_change(self):
    # a time step above GAP between rows splits it even when the qualifying frames are within MERGE_GAP_S
    self.assertEqual(len(episodes([mk(0.0), mk(0.25, vrel=0.0), mk(0.3)])), 2)
    self.assertEqual(len(episodes([mk(0.0), mk(0.05), mk(0.1, route="r2", vrel=0.0), mk(0.15, route="r2")])), 2)
    self.assertEqual(len(episodes([mk(0.0), mk(0.05, route="r2", vrel=0.0), mk(0.1)])), 2)

  def test_episode_fields(self):
    rows = [mk(0.0, lead=False), mk(59.95, lead=False)]
    rows += [mk(60.0 + 0.05 * i, d=60.0 - 1.2 * i, vrel=-24.0, a_cmd=a, a_target=at, a_ego=ae, brake=b, fcw=f)
             for i, (a, at, ae, b, f) in enumerate([(0.0, 0.0, 0.0, False, False), (-0.5, -0.8, 0.0, False, False),
                                                    (-2.0, -2.5, -0.5, False, False), (-1.0, -3.0, -1.5, True, True)])]
    rows.append(mk(60.2, lead=False))
    (e,) = episodes(rows)
    self.assertEqual(e["route"], "r1")
    self.assertAlmostEqual(e["start_min"], 1.0)
    self.assertAlmostEqual(e["duration_s"], 0.15)
    self.assertAlmostEqual(e["min_ttc"], 56.4 / 24.0)
    self.assertAlmostEqual(e["min_d_rel"], 56.4)
    self.assertAlmostEqual(e["mph"], 25.0 * close_call_report.MPH)
    self.assertTrue(e["long_active"])
    self.assertEqual(e["min_a_cmd"], -2.0)
    self.assertAlmostEqual(e["a_cmd_after_s"], 0.10)
    self.assertEqual(e["min_a_target"], -3.0)
    self.assertEqual(e["min_a_ego"], -1.5)
    self.assertAlmostEqual(e["brake_after_s"], 0.15)
    self.assertTrue(e["fcw"])

  def test_driver_and_fcw_flags(self):
    (e,) = episodes(run(5, long=False))
    self.assertFalse(e["long_active"])
    self.assertIsNone(e["brake_after_s"])
    self.assertFalse(e["fcw"])
    self.assertEqual(e["a_cmd_after_s"], 0.0)  # nothing asked: the first frame holds the minimum
    (e,) = episodes(run(5) + [mk(0.25, brake=True)])
    self.assertAlmostEqual(e["brake_after_s"], 0.25)
    (e,) = episodes(run(5, brake=True))  # already braking when TTC drops below 3 s
    self.assertEqual(e["brake_after_s"], 0.0)

  def test_band_totals(self):
    mph = 1 / close_call_report.MPH
    rows = run(3, v=20 * mph, d=10.0, vrel=-10.0, fcw=True)  # 20 mph, TTC 1 s
    rows += run(3, t0=10.0, v=40 * mph, d=10.0, vrel=-5.0, long=False, brake=True)  # 40 mph, TTC 2 s
    rows += run(3, t0=20.0, v=60 * mph, d=10.0, vrel=-5.0)  # 60 mph, TTC 2 s
    rows += run(3, t0=30.0, v=60 * mph, d=10.0, vrel=-2.0)  # 60 mph, TTC 5 s: driven but no close call
    b = close_call_report.summarize(rows)["bands"]
    low, mid, high = b["<34 mph"], b["34-55"], b[">55 mph"]
    self.assertEqual((low["episodes"], mid["episodes"], high["episodes"]), (1, 1, 1))
    self.assertEqual((low["fcw"], mid["fcw"], high["fcw"]), (1, 0, 0))
    self.assertEqual((low["braked"], mid["braked"], high["braked"]), (0, 1, 0))
    self.assertEqual((low["long_active"], mid["long_active"], high["long_active"]), (1, 0, 1))
    self.assertAlmostEqual(low["min_ttc"], 1.0)
    self.assertAlmostEqual(high["min_ttc"], 2.0)
    self.assertAlmostEqual(high["seconds"], 2 * DT)
    # minutes come from timestamps: the last row before the 9.9 s hole counts GAP (0.2 s), the last row of the route DT
    self.assertAlmostEqual(high["minutes"], (5 * DT + GAP) / 60)
    self.assertAlmostEqual(high["long_minutes"], (5 * DT + GAP) / 60)
    self.assertAlmostEqual(mid["long_minutes"], 0.0)

  def test_minutes_from_timestamps(self):
    # 0.05 s steps with one dropped frame (0.15 missing): the row before the hole stands for 0.1 s
    rows = [mk(t) for t in (0.0, 0.05, 0.1, 0.2, 0.25)]
    b = close_call_report.summarize(rows)["bands"][">55 mph"]
    self.assertAlmostEqual(b["minutes"], (0.05 + 0.05 + 0.1 + 0.05 + DT) / 60)  # 0.30 s, not 5 * DT
    self.assertAlmostEqual(b["long_minutes"], b["minutes"])
    # long_minutes counts only the rows with op long active, each for its own time
    rows = [mk(0.0, long=False), mk(0.05, long=False), mk(0.15), mk(0.2)]
    b = close_call_report.summarize(rows)["bands"][">55 mph"]
    self.assertAlmostEqual(b["minutes"], (0.05 + 0.1 + 0.05 + DT) / 60)
    self.assertAlmostEqual(b["long_minutes"], (0.05 + DT) / 60)
    # a step above GAP counts GAP, and the last row of each route counts DT
    rows = [mk(0.0), mk(5.0), mk(100.0, route="r2"), mk(100.05, route="r2")]
    self.assertAlmostEqual(close_call_report.summarize(rows)["bands"][">55 mph"]["minutes"], (GAP + DT + DT + DT) / 60)
    # bands take each row's own time
    mph = 1 / close_call_report.MPH
    rows = [mk(0.0, v=20 * mph), mk(0.1, v=60 * mph), mk(0.15, v=60 * mph)]
    b = close_call_report.summarize(rows)["bands"]
    self.assertAlmostEqual(b["<34 mph"]["minutes"], 0.1 / 60)
    self.assertAlmostEqual(b[">55 mph"]["minutes"], 0.1 / 60)

  def test_min_ttc_per_band_is_the_lowest(self):
    rows = run(2, d=50.0, vrel=-20.0) + run(2, t0=5.0, d=30.0, vrel=-20.0)
    self.assertAlmostEqual(close_call_report.summarize(rows)["bands"][">55 mph"]["min_ttc"], 1.5)

  def test_format_report(self):
    lines = close_call_report.format_report(close_call_report.summarize(run(3)))
    self.assertTrue(all(isinstance(x, str) for x in lines))
    self.assertTrue(any("close calls (TTC < 3 s): 1" in x for x in lines))
    self.assertTrue(any("driver brake none" in x for x in lines))
    self.assertTrue(close_call_report.format_report(close_call_report.summarize([])))

  def test_docs_and_prepush(self):
    self.assertIn("tools/ody/tests", (ROOT / "tools/ody/prepush.sh").read_text())
    self.assertIn("drive_report/close_call_report.py", (ROOT / "tools/ody/README.md").read_text())


if __name__ == "__main__":
  unittest.main()
