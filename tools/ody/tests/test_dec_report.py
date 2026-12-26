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


def highway_rows():
  return (run(3, reason="curve", lead=True) + [mk(0.15, 70, state="acc")]
          + [mk(0.2, 70), mk(0.25, 70)]
          + [mk(0.3, 70, reason="collision"), mk(0.35, 70, reason="collision")]
          + run(2, reason="slowing", route="r2") + [mk(0.1, 70, state="acc", counted=False, brake=True, route="r2")])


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
    rows += [mk(10 + i * DT, 20, counted=False) for i in range(5)]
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

  def test_docs_and_prepush(self):
    self.assertIn("tools/ody/tests", (ROOT / "tools/ody/prepush.sh").read_text())
    self.assertIn("drive_report/dec_report.py", (ROOT / "tools/ody/README.md").read_text())

  def test_dropped_frame(self):
    report = dec_report.summarize([mk(t, 70) for t in (0, 0.05, 0.15, 0.2)])
    band = report["bands"][">55 mph"]
    self.assertAlmostEqual(band["blended_s_by_reason"]["stopAhead"], 0.25)
    self.assertAlmostEqual(band["active_min"], 0.25 / 60)
    (episode,) = report["episodes"]
    self.assertAlmostEqual(episode["duration_s"], 0.25)

  def test_doubled_frame(self):
    report = dec_report.summarize([mk(t, 70) for t in (0, 0.05, 0.05, 0.1)])
    self.assertAlmostEqual(report["bands"][">55 mph"]["blended_s_by_reason"]["stopAhead"], 0.15)
    (episode,) = report["episodes"]
    self.assertAlmostEqual(episode["duration_s"], 0.15)

  def test_gap_stops_duration(self):
    report = dec_report.summarize([mk(t, 70) for t in (0, 0.05, 0.5, 0.55)])
    self.assertAlmostEqual(report["bands"][">55 mph"]["blended_s_by_reason"]["stopAhead"], 0.2)
    self.assertEqual(len(report["episodes"]), 2)
    for episode in report["episodes"]:
      self.assertAlmostEqual(episode["duration_s"], 0.1)

  def test_highway_rule(self):
    rows = highway_rows()
    rule = dec_report.highway_rule(rows)
    acc, blended = rule["to_acc"], rule["stay_blended"]
    for result, expected in [(acc, {"curve": 0.15, "slowing": 0.1}), (blended, {"stopAhead": 0.1, "collision": 0.1})]:
      self.assertEqual(set(result["s_by_reason"]), set(expected))
      for reason, seconds in expected.items():
        self.assertAlmostEqual(result["s_by_reason"][reason], seconds)
    self.assertEqual((acc["episodes"], acc["with_lead"], acc["with_pedal"]), (2, 1, 1))
    self.assertEqual(blended["episodes"], 1)

    rule = dec_report.highway_rule(rows, keep=())
    self.assertEqual(set(rule["stay_blended"]["s_by_reason"]), {"collision"})
    self.assertAlmostEqual(rule["stay_blended"]["s_by_reason"]["collision"], 0.1)
    self.assertAlmostEqual(rule["to_acc"]["s_by_reason"]["stopAhead"], 0.1)

    rule = dec_report.highway_rule(rows, min_mph=80)
    for key in ("to_acc", "stay_blended"):
      self.assertEqual(rule[key]["s_by_reason"], {})
      self.assertEqual(rule[key]["episodes"], 0)

  def test_format_report_highway_rule(self):
    lines = dec_report.format_report(dec_report.summarize(highway_rows()))
    self.assertTrue(any("highway rule" in line for line in lines))
    self.assertTrue(any(line.startswith("  would be ACC:") for line in lines))


if __name__ == "__main__":
  unittest.main()
