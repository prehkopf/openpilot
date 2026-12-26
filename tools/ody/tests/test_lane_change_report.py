import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "drive_report"))
import lane_change_report as report

ROOT = Path(__file__).resolve().parents[3]


def mk(t, state="off", direction="none", v=25.0, edge_left=False, pressed=False, torque=0.0, logged_left=False, route="r1"):
  if edge_left:
    stds, probs, y0 = (0.2, 0.9), (0.05, 0.9, 0.9, 0.9), (2.0, -3.0)
  else:
    stds, probs, y0 = (0.9, 0.9), (0.9, 0.9, 0.9, 0.9), (5.0, -5.0)
  return report.Row(route, t, v, state, direction, pressed, torque, logged_left, False, stds, probs, y0)


def attempt(edge_left=True, direction="left"):
  return ([mk(i * 0.05) for i in range(5)]
          + [mk(i * 0.05, "preLaneChange", direction, edge_left=edge_left, pressed=True, torque=1.0) for i in range(5, 35)]
          + [mk(i * 0.05, "laneChangeStarting", direction) for i in range(35, 45)] + [mk(45 * 0.05)])


class TestLaneChangeReport(unittest.TestCase):
  def test_empty(self):
    with patch.object(report, "load_relc") as load:
      result = report.summarize([])
    load.assert_not_called()
    self.assertEqual(result["episodes"], [])
    for key in ("attempts", "completed", "would_block", "would_stop", "would_stop_nudged", "logged_block"):
      self.assertEqual(result[key], 0)

  def test_load_relc_and_model_timestep(self):
    self.assertTrue(report.load_relc().RoadEdgeLaneChangeController().enabled)
    self.assertIn("DT_MDL = 0.05", (ROOT / "openpilot/common/realtime.py").read_text(encoding="utf-8"))

  def test_edge_reaction_and_speed(self):
    edges = report.simulate_edges([mk(i * 0.05, edge_left=True) for i in range(30)])
    first_block = next((i for i, (left, _) in enumerate(edges) if left), None)
    self.assertTrue(all(not left for left, _ in edges[:19]), f"first block at row {first_block}")
    self.assertTrue(all(left for left, _ in edges[21:]), f"first block at row {first_block}")
    self.assertFalse(any(right for _, right in edges))
    self.assertEqual(report.simulate_edges([mk(i * 0.05, edge_left=True, v=5.0) for i in range(30)]), [(False, False)] * 30)

  def test_edge_timer_resets_at_route_and_gap(self):
    first = [mk(i * 0.05, edge_left=True) for i in range(15)]
    for tail in ([mk(i * 0.05, edge_left=True, route="r2") for i in range(15)],
                 [mk(2 + i * 0.05, edge_left=True) for i in range(15)]):
      self.assertEqual(report.simulate_edges(first + tail), [(False, False)] * 30)

  def test_would_block_a_nudged_lane_change(self):
    result = report.summarize(attempt())
    for key in ("attempts", "completed", "would_block", "would_stop", "would_stop_nudged"):
      self.assertEqual(result[key], 1)
    self.assertEqual(result["logged_block"], 0)
    self.assertEqual(result["by_direction"]["left"], {"attempts": 1, "would_stop": 1})

  def test_no_edge_or_wrong_nudge_direction(self):
    result = report.summarize(attempt(edge_left=False))
    self.assertEqual((result["would_block"], result["would_stop"]), (0, 0))
    (episode,) = report.summarize(attempt(direction="right"))["episodes"]
    self.assertFalse(episode["nudge"])
    self.assertFalse(episode["nudge_at_start"])

  def test_attempts_restart_when_returning_to_pre(self):
    rows = [mk(0, "laneChangeStarting"), mk(0.05, "preLaneChange", "left"), mk(0.1, "laneChangeStarting", "left"),
            mk(0.15, "preLaneChange", "left"), mk(0.2)]
    result = report.summarize(rows)
    self.assertEqual((result["attempts"], result["completed"]), (2, 1))

  def test_logged_block_and_direction_fallback(self):
    result = report.summarize([mk(0, "preLaneChange", logged_left=True), mk(0.05, "preLaneChange", "left"), mk(0.1)])
    self.assertEqual(result["logged_block"], 1)
    self.assertEqual(result["episodes"][0]["direction"], "left")

  def test_report_and_docs(self):
    lines = report.format_report(report.summarize(attempt()))
    self.assertTrue(all(isinstance(line, str) for line in lines))
    self.assertIn("lane-change attempts", lines[0])
    self.assertIn("drive_report/lane_change_report.py", (ROOT / "tools/ody/README.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
  unittest.main()
