import pathlib
import sys
import unittest

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "drive_report"))
import launch_metrics as lm  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[3]


def synth():
  t = np.arange(101) * 0.05
  standstill = t < 1.0
  a = np.where(t >= 1.0, 1.0, 0.0)
  v = np.clip(t - 1.0, 0, None)
  return t, v, a, standstill, a + 0.2


class TestLaunchResponse(unittest.TestCase):
  def test_synthetic(self):
    t, v, a, ss, cmd = synth()
    r = lm.launch_response(t, v, a, ss, cmd, 0.5, 2.0)
    self.assertAlmostEqual(r["t_to_target"], 2.0, places=6)
    self.assertEqual(r["peak_a"], 1.0)
    self.assertAlmostEqual(r["peak_cmd"], 1.2)

  def test_ramp_jerk(self):
    t = np.arange(101) * 0.05
    r = lm.launch_response(t, np.zeros(101), 2 * t, np.zeros(101, dtype=bool), 2 * t, 0.0, 2.0)
    self.assertAlmostEqual(r["jerk_p95"], 2.0)
    self.assertIsNone(r["t_to_target"])

  def test_single_spike_ignored(self):
    t = np.arange(101) * 0.05
    a = np.zeros(101)
    a[50] = 5.0
    r = lm.launch_response(t, np.zeros(101), a, np.zeros(101, dtype=bool), a, 0.0, 2.0)
    self.assertEqual(r["jerk_p95"], 0.0)

  def test_two_rows(self):
    t = np.arange(10) * 0.05
    r = lm.launch_response(t, np.zeros(10), np.arange(10.0), np.zeros(10, dtype=bool), np.zeros(10), t[8], 2.0)
    self.assertEqual(r["jerk_p95"], 0.0)

  def test_never_reaches_target(self):
    t, v, a, ss, cmd = synth()
    r = lm.launch_response(t, np.minimum(v, 1.0), a, ss, cmd, 0.5, 2.0)
    self.assertIsNone(r["t_to_target"])

  def test_t_start_after_all(self):
    t, v, a, ss, cmd = synth()
    with self.assertRaises(ValueError):
      lm.launch_response(t, v, a, ss, cmd, 100.0, 2.0)

  def test_summarize(self):
    rs = [{"peak_a": 1.0, "jerk_p95": 2.0, "peak_cmd": 1.5, "t_to_target": 2.0},
          {"peak_a": 2.0, "jerk_p95": 4.0, "peak_cmd": 2.5, "t_to_target": None},
          {"peak_a": 3.0, "jerk_p95": 6.0, "peak_cmd": 3.5, "t_to_target": 4.0}]
    s = lm.summarize(rs)
    self.assertEqual(s["n"], 3)
    self.assertEqual(s["peak_a"], 2.0)
    self.assertEqual(s["jerk_p95"], 4.0)
    self.assertEqual(s["peak_cmd"], 2.5)
    self.assertEqual(s["t_to_target"], 3.0)
    self.assertEqual(s["reached"], 2)

  def test_summarize_empty(self):
    s = lm.summarize([])
    self.assertEqual(s["n"], 0)
    for k in ("peak_a", "jerk_p95", "peak_cmd", "t_to_target"):
      self.assertIsNone(s[k])


class TestWiring(unittest.TestCase):
  def test_launch_eval(self):
    src = (ROOT / "tools/ody/drive_report/launch_eval.py").read_text(encoding="utf-8")
    for s in ("from launch_metrics import", "launch_response(", "summarize("):
      self.assertIn(s, src)

  def test_stop_launch_report(self):
    src = (ROOT / "tools/ody/drive_report/stop_launch_report.py").read_text(encoding="utf-8")
    self.assertNotIn("== 33", src)
    self.assertIn("longitudinalPlanSP", src)
    self.assertIn("desiredAcceleration", src)


if __name__ == "__main__":
  unittest.main()
