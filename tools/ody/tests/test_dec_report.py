import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "drive_report"))
import dec_report

ROOT = Path(__file__).resolve().parents[3]
DT = dec_report.DT


def mk(t, mph, state="blended", reason="stopAhead", source="e2e", counted=True, gas=False, brake=False, a=-0.5, lead=False, route="r1"):
  return dec_report.Row(route, t, mph, gas, brake, counted, counted, counted, counted, state, reason, source, a, lead)


def run(n, mph=70, t0=0.0, **kw):
  return [mk(t0 + i * DT, mph, **kw) for i in range(n)]


class TestDecReport(unittest.TestCase):
  def test_empty(self):
    s = dec_report.summarize([])
    self.assertEqual(list(s["bands"]), ["<34 mph", "34-55", ">55 mph"])
    for b in s["bands"].values():
      self.assertEqual(b, {"active_min": 0.0, "blended_share": 0.0, "blended_s_by_reason": {}, "e2e_share": 0.0})
    self.assertEqual(s["episodes"], [])

  def test_band_split(self):
    mphs = [20, 33.9, 34, 54.9, 55, 70]
    rows = [mk(i * DT, m, state="acc") for i, m in enumerate(mphs)]
    rows += [mk((len(mphs) + i) * DT, 20, counted=False) for i in range(5)]
    b = dec_report.summarize(rows)["bands"]
    self.assertAlmostEqual(b["<34 mph"]["active_min"], 2 * DT / 60)
    self.assertAlmostEqual(b["34-55"]["active_min"], 2 * DT / 60)
    self.assertAlmostEqual(b[">55 mph"]["active_min"], 2 * DT / 60)

  def test_shares(self):
    rows = [mk(i * DT, 40, state="acc") for i in range(6)]
    rows += [mk((6 + i) * DT, 40, source="e2e" if i < 3 else "lead0") for i in range(4)]
    b = dec_report.summarize(rows)["bands"]["34-55"]
    self.assertAlmostEqual(b["blended_share"], 0.4)
    self.assertAlmostEqual(b["e2e_share"], 0.75)

  def test_reasons(self):
    rows = [mk(0, 40), mk(0.05, 40), mk(0.1, 40, reason="curve"), mk(0.15, 40, reason=None)]
    r = dec_report.summarize(rows)["bands"]["34-55"]["blended_s_by_reason"]
    self.assertEqual(set(r), {"stopAhead", "curve", "none"})
    self.assertAlmostEqual(r["stopAhead"], 0.1)
    self.assertAlmostEqual(r["curve"], 0.05)
    self.assertAlmostEqual(r["none"], 0.05)

  def test_pre_reason_drive(self):
    rows = [mk(i * DT, 70, reason="") for i in range(3)]
    s = dec_report.summarize(rows)
    self.assertEqual(s["bands"][">55 mph"]["blended_s_by_reason"], {"none": 3 * DT})
    self.assertEqual(s["episodes"][0]["reasons"], ["none"])

  def test_episode_edges(self):
    self.assertEqual(dec_report.summarize(run(5, mph=50))["episodes"], [])
    self.assertEqual(len(dec_report.summarize([mk(i * DT, 55.0) for i in range(5)])["episodes"]), 1)
    rows = [mk(i * DT, 70) for i in range(3)] + [mk(0.15, 70, state="acc")] + [mk(0.2 + i * DT, 70) for i in range(2)]
    self.assertEqual(len(dec_report.summarize(rows)["episodes"]), 2)
    rows = [mk(0, 70), mk(0.05, 70), mk(1.05, 70), mk(1.1, 70)]
    self.assertEqual(len(dec_report.summarize(rows)["episodes"]), 2)
    rows = [mk(i * DT, 70, route="r1") for i in range(3)] + [mk(i * DT, 70, route="r2") for i in range(3)]
    self.assertEqual(len(dec_report.summarize(rows)["episodes"]), 2)

    rows = [mk(0, 40, state="acc"), mk(60, 70, reason="slowing", a=-0.2), mk(60.05, 70, reason="stopAhead", a=-1.2, lead=True),
            mk(60.1, 70, reason="stopAhead", a=-0.4)]
    (e,) = dec_report.summarize(rows)["episodes"]
    self.assertAlmostEqual(e["start_min"], 1.0)
    self.assertAlmostEqual(e["duration_s"], 3 * DT)
    self.assertAlmostEqual(e["min_a_target"], -1.2)
    self.assertTrue(e["lead"])
    self.assertEqual(e["reasons"], ["slowing", "stopAhead"])
    self.assertFalse(e["pedal"])

  def test_pedal_window(self):
    ep = [mk(i * DT, 70) for i in range(3)]
    last = ep[-1].t
    p = dec_report.summarize(ep + [mk(last + 2.9, 70, counted=False, brake=True)])["episodes"][0]["pedal"]
    self.assertTrue(p)
    p = dec_report.summarize(ep + [mk(last + 3.1, 70, counted=False, brake=True)])["episodes"][0]["pedal"]
    self.assertFalse(p)
    p = dec_report.summarize(ep + [mk(last + 1.0, 70, counted=False, gas=True, route="r2")])["episodes"][0]["pedal"]
    self.assertFalse(p)

  def test_format_report(self):
    lines = dec_report.format_report(dec_report.summarize([mk(i * DT, 70) for i in range(3)]))
    self.assertTrue(all(isinstance(x, str) for x in lines))
    self.assertTrue(any(">55 mph" in x for x in lines))
    self.assertTrue(any("highway rule" in x for x in lines))
    self.assertTrue(any("would stay in ACC" in x for x in lines))

  def test_durations_from_timestamps(self):
    self.assertEqual(dec_report.durations([]), [])
    ts = [0.0, 0.05, 0.1, 0.2, 0.25]  # the frame at 0.15 was dropped
    d = dec_report.durations([mk(t, 70) for t in ts])
    for got, want in zip(d, [0.05, 0.05, 0.1, 0.05, DT], strict=True):
      self.assertAlmostEqual(got, want)
    d = dec_report.durations([mk(0, 70), mk(5.0, 70), mk(5.05, 70, route="r2"), mk(5.1, 70, route="r2")])
    for got, want in zip(d, [dec_report.GAP, DT, 0.05, DT], strict=True):
      self.assertAlmostEqual(got, want)

  def test_dropped_frame_keeps_time(self):
    ts = [0.0, 0.05, 0.1, 0.2, 0.25, 0.3]  # 0.15 dropped, still one episode of 0.35 s
    rows = [mk(t, 70) for t in ts]
    s = dec_report.summarize(rows)
    (e,) = s["episodes"]
    self.assertAlmostEqual(e["duration_s"], 0.35)
    self.assertAlmostEqual(s["bands"][">55 mph"]["active_min"] * 60, 0.35)
    self.assertAlmostEqual(s["bands"][">55 mph"]["blended_s_by_reason"]["stopAhead"], 0.35)

  def test_gap_over_limit_ends_episode_and_counts_cap(self):
    rows = [mk(0, 70), mk(0.05, 70), mk(5.0, 70), mk(5.05, 70)]
    s = dec_report.summarize(rows)
    self.assertEqual([round(e["duration_s"], 6) for e in s["episodes"]], [0.05 + dec_report.GAP, 2 * DT])
    self.assertAlmostEqual(s["bands"][">55 mph"]["blended_s_by_reason"]["stopAhead"], 0.05 + dec_report.GAP + 2 * DT)

  def test_50_hz_rows_count_their_own_time(self):
    rows = [mk(i * 0.02, 70) for i in range(50)]  # 50 Hz: every row but the last counts 0.02 s, the last counts DT
    s = dec_report.summarize(rows)
    self.assertAlmostEqual(s["episodes"][0]["duration_s"], 49 * 0.02 + DT, places=6)

  def test_shares_by_time(self):
    # 0.1 s blended by e2e, then 0.25 s by lead0 on a wider row spacing, then 0.05 s acc; a row count would give 2 of 5
    rows = [mk(0.0, 40, source="e2e"), mk(0.05, 40, source="e2e"), mk(0.1, 40, source="lead0"), mk(0.2, 40, source="lead0")]
    rows += [mk(0.3, 40, source="lead0"), mk(0.35, 40, state="acc")]
    b = dec_report.summarize(rows)["bands"]["34-55"]
    self.assertAlmostEqual(b["e2e_share"], 0.1 / 0.35)
    self.assertAlmostEqual(b["blended_share"], 0.35 / 0.4)


def hrow(t, reason, mph=70, **kw):
  return mk(t, mph, reason=reason, **kw)


class TestHighwayRule(unittest.TestCase):
  def rows(self):
    # 70 mph: curve 1.0 s with a lead, slowing 0.5 s, stopAhead 1.0 s; with a gap, then collision 0.5 s; then 40 mph curve
    r = [hrow(i * DT, "curve", lead=(i == 3)) for i in range(20)]
    r += [hrow(1.0 + i * DT, "slowing") for i in range(10)]
    r += [hrow(1.5 + i * DT, "stopAhead") for i in range(20)]
    r += [hrow(10.0 + i * DT, "collision") for i in range(10)]
    r += [hrow(11.0 + i * DT, "curve", mph=40) for i in range(10)]
    return r

  def test_split_by_reason(self):
    out = dec_report.highway_rule(self.rows())
    acc, bl = out["acc"], out["blended"]
    self.assertAlmostEqual(acc["seconds"], 1.5)
    self.assertEqual(acc["episodes"], 1)  # curve then slowing are one stretch that stays in ACC
    self.assertAlmostEqual(acc["by_reason"]["curve"]["seconds"], 1.0)
    self.assertAlmostEqual(acc["by_reason"]["slowing"]["seconds"], 0.5)
    self.assertEqual(acc["by_reason"]["curve"]["episodes"], 1)
    self.assertEqual(acc["with_lead"], 1)
    self.assertEqual(acc["with_pedal"], 0)
    # the last row before each hole in the log counts GAP (0.2 s), not one frame
    self.assertAlmostEqual(bl["seconds"], 1.8)
    self.assertEqual(bl["episodes"], 2)
    self.assertAlmostEqual(bl["by_reason"]["stopAhead"]["seconds"], 1.15)
    self.assertAlmostEqual(bl["by_reason"]["collision"]["seconds"], 0.65)
    self.assertNotIn("curve", bl["by_reason"])
    # all the >= 55 mph blended time is accounted for, and the 40 mph rows are not
    self.assertAlmostEqual(acc["seconds"] + bl["seconds"], sum(dec_report.durations(self.rows())[:60]))

  def test_pedal_and_lead_counted_for_acc_episodes(self):
    rows = self.rows()
    rows.append(hrow(1.5 + 2.9, "x", mph=30, counted=False, brake=True))  # inside the 3 s after the slowing stretch
    out = dec_report.highway_rule(sorted(rows, key=lambda r: r.t))
    self.assertEqual(out["acc"]["with_pedal"], 1)
    out = dec_report.highway_rule(self.rows())
    self.assertEqual(out["acc"]["with_pedal"], 0)

  def test_collision_always_kept(self):
    for keep in ((), ("stopAhead",), ("stopped",)):
      out = dec_report.highway_rule(self.rows(), keep=keep)
      self.assertIn("collision", out["keep"])
      self.assertIn("collision", out["blended"]["by_reason"])
      self.assertNotIn("collision", out["acc"]["by_reason"])
    # the keep set is a parameter, the others can be dropped
    out = dec_report.highway_rule(self.rows(), keep=())
    self.assertIn("stopAhead", out["acc"]["by_reason"])
    self.assertEqual(out["keep"], ("collision",))

  def test_min_mph(self):
    rows = [hrow(i * DT, "curve", mph=60) for i in range(4)]
    self.assertAlmostEqual(dec_report.highway_rule(rows)["acc"]["seconds"], 4 * DT)
    out = dec_report.highway_rule(rows, min_mph=65)
    self.assertEqual((out["acc"]["seconds"], out["acc"]["episodes"]), (0.0, 0))

  def test_time_from_timestamps_and_empty(self):
    out = dec_report.highway_rule([hrow(0.0, "curve"), hrow(0.05, "curve"), hrow(0.15, "curve")])  # frame at 0.1 dropped
    self.assertAlmostEqual(out["acc"]["seconds"], 0.15 + DT)
    out = dec_report.highway_rule([])
    self.assertEqual((out["acc"]["seconds"], out["blended"]["seconds"], out["acc"]["episodes"]), (0.0, 0.0, 0))

  def test_uncounted_rows_ignored(self):
    rows = [hrow(i * DT, "curve", counted=False) for i in range(5)] + [hrow(1.0 + i * DT, "curve", state="acc") for i in range(5)]
    out = dec_report.highway_rule(rows)
    self.assertEqual((out["acc"]["episodes"], out["blended"]["episodes"]), (0, 0))

  def test_summarize_carries_rule(self):
    self.assertEqual(dec_report.summarize(self.rows())["rule"], dec_report.highway_rule(self.rows()))

  def test_docs_and_prepush(self):
    self.assertIn("tools/ody/tests", (ROOT / "tools/ody/prepush.sh").read_text())
    self.assertIn("drive_report/dec_report.py", (ROOT / "tools/ody/README.md").read_text())


if __name__ == "__main__":
  unittest.main()
