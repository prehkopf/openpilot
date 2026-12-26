import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "drive_report"))
import close_call_report as report

ROOT = Path(__file__).resolve().parents[3]


def mk(t, **overrides):
  defaults = {"route": "r1", "t": t, "lead": True, "d_rel": 50, "v_rel": 0, "v_ego": 25, "a_ego": 0, "brake": False,
              "long_active": True, "accel": 0, "a_target": 0, "fcw": False}
  return report.Row(**(defaults | overrides))


def close(t, **overrides):
  return mk(t, **({"d_rel": 12, "v_rel": -8} | overrides))


class TestCloseCallReport(unittest.TestCase):
  def test_empty(self):
    summary = report.summarize([])
    self.assertEqual(summary["episodes"], [])
    self.assertEqual(list(summary["bands"]), ["<34 mph", "34-55", ">55 mph"])
    empty = {"episodes": 0, "seconds": 0.0, "op_long": 0, "fcw": 0, "driver_brake": 0}
    self.assertTrue(all(band == empty for band in summary["bands"].values()))

  def test_non_close_rows(self):
    for row in (mk(0, lead=False, v_rel=-10, d_rel=10), mk(0, v_rel=3, d_rel=5), mk(0, v_rel=-2, d_rel=40),
                mk(0, v_ego=1.5, v_rel=-1, d_rel=2), mk(0, d_rel=24, v_rel=-8), close(0, v_ego=2.0)):
      with self.subTest(row=row):
        self.assertEqual(report.summarize([row])["episodes"], [])

  def test_closing_episode(self):
    accel = [0, -1, -3, -2, -1, 0]
    rows = [close(i * 0.05, d_rel=20 - 1.6 * i, accel=a, a_ego=a / 2, a_target=a / 3) for i, a in enumerate(accel)]
    (episode,) = report.summarize(rows)["episodes"]
    self.assertAlmostEqual(episode["duration_s"], 0.25)
    self.assertAlmostEqual(episode["min_ttc"], 1.5)
    self.assertAlmostEqual(episode["min_d_rel"], 12)
    self.assertAlmostEqual(episode["start_mph"], 25 * report.MPH)
    self.assertEqual(episode["min_accel"], -3)
    self.assertAlmostEqual(episode["accel_delay_s"], 0.1)
    self.assertEqual(episode["min_a_ego"], -1.5)
    self.assertEqual(episode["min_a_target"], -1.0)
    self.assertFalse(episode["fcw"])

  def test_inactive_longitudinal_command(self):
    (episode,) = report.summarize([close(0, long_active=False), close(0.05, long_active=False)])["episodes"]
    self.assertFalse(episode["long_active"])
    self.assertIsNone(episode["min_accel"])
    self.assertIsNone(episode["accel_delay_s"])

  def test_brake_window(self):
    rows = [close(0), close(0.05)]
    for brake, expected in [(mk(1.05, brake=True), 1.05), (mk(3.55, brake=True), None),
                            (mk(1.05, brake=True, route="r2"), None)]:
      with self.subTest(brake=brake):
        (episode,) = report.summarize([*rows, brake])["episodes"]
        self.assertEqual(episode["brake_s"], expected)

  def test_forward_collision_warning_window(self):
    for warning in (close(0.05, fcw=True), mk(0.5, fcw=True)):
      (episode,) = report.summarize([close(0), warning])["episodes"]
      self.assertTrue(episode["fcw"])
    (episode,) = report.summarize([close(0), mk(0.5, fcw=True, route="r2")])["episodes"]
    self.assertFalse(episode["fcw"])

  def test_episode_splits(self):
    for rows in ([close(0), close(0.5)], [close(0), close(0.05, route="r2")], [close(0), mk(0.05), close(0.1)]):
      self.assertEqual(len(report.summarize(rows)["episodes"]), 2)

  def test_speed_band_totals(self):
    rows = [close(0, route="low", v_ego=20 / report.MPH, long_active=False),
            close(0.05, route="low", v_ego=20 / report.MPH, long_active=False),
            close(0, route="mid", v_ego=40 / report.MPH, fcw=True), close(0.05, route="mid", v_ego=40 / report.MPH),
            close(0, route="high", v_ego=70 / report.MPH, brake=True), close(0.05, route="high", v_ego=70 / report.MPH)]
    bands = report.summarize(rows)["bands"]
    for band, counts in zip(bands.values(), [(0, 0, 0), (1, 1, 0), (1, 0, 1)], strict=True):
      self.assertEqual(band["episodes"], 1)
      self.assertAlmostEqual(band["seconds"], 0.05)
      self.assertEqual((band["op_long"], band["fcw"], band["driver_brake"]), counts)

  def test_report_and_docs(self):
    lines = report.format_report(report.summarize([close(0)]))
    self.assertTrue(all(isinstance(line, str) for line in lines))
    self.assertIn("close calls (TTC < 3 s): 1", lines)
    self.assertIn("driver brake none", lines[-1])
    self.assertIn("drive_report/close_call_report.py", (ROOT / "tools/ody/README.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
  unittest.main()
