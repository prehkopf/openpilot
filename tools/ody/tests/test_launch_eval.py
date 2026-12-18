import ast
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "drive_report"))

import launch_eval as le  # noqa: E402


class FakeLaunch:
  def __init__(self):
    self.active = False

  def update(self, standstill, v, e2e, a_e2e, stop, mv, ma, action_t):
    self.active = bool(e2e)
    return a_e2e + 1.0 if self.active else a_e2e


def row(t, active, long_on=True, v=0.0, gas=False, lead=None, plan_a=0.0, a_e2e=0.1):
  return (t, v == 0.0, v, 0.0, gas, active, long_on, a_e2e, False, [], [], plan_a, lead, 0.0)


def run(rows):
  return le.launch_episodes(rows, 0.55, FakeLaunch())


class TestLaunchEval(unittest.TestCase):
  def test_gap_uses_timestamps(self):
    rows = [
      row(100.0, False), row(100.05, False),
      row(100.1, True, lead=(20.0, 3.0)), row(100.15, True, gas=True), row(100.2, True),
      row(100.7, True), row(100.75, True), row(100.8, True, v=1.5),
      row(100.85, False), row(100.9, False),
    ]
    eps, active_s = run(rows)
    self.assertEqual(len(eps), 1)
    e = eps[0]
    self.assertAlmostEqual(e["start"], 100.1, places=6)
    self.assertAlmostEqual(e["end"], 100.85, places=6)
    self.assertAlmostEqual(e["duration"], 0.75, places=6)
    self.assertAlmostEqual(e["t"], 0.1, places=6)
    self.assertEqual(e["lead"], (20.0, 3.0))
    self.assertTrue(e["gas"])
    self.assertEqual(e["v_end"], 1.5)
    self.assertEqual(len(e["asks"]), 6)
    self.assertEqual(e["i0"], 2)
    self.assertAlmostEqual(active_s, 0.75, places=6)

  def test_long_off_no_episode(self):
    rows = [row(i * 0.05, True, long_on=False) for i in range(10)]
    self.assertEqual(run(rows), ([], 0.0))

  def test_two_launches(self):
    rows = [row(0.0, False), row(0.05, True), row(0.1, True), row(0.15, False), row(0.2, False),
            row(0.25, True), row(0.3, True), row(0.35, True), row(0.4, False)]
    eps, _ = run(rows)
    self.assertEqual(len(eps), 2)
    self.assertAlmostEqual(eps[0]["start"], 0.05, places=6)
    self.assertAlmostEqual(eps[0]["duration"], 0.10, places=6)
    self.assertAlmostEqual(eps[1]["start"], 0.25, places=6)
    self.assertAlmostEqual(eps[1]["duration"], 0.15, places=6)

  def test_open_at_end_closed(self):
    rows = [row(9.8 + i * 0.05, False) for i in range(4)] + [row(10.0 + i * 0.05, True) for i in range(5)]
    eps, _ = run(rows)
    self.assertEqual(len(eps), 1)
    self.assertAlmostEqual(eps[0]["end"], 10.2, places=6)
    self.assertAlmostEqual(eps[0]["duration"], 0.2, places=6)

  def test_empty_rows(self):
    self.assertEqual(le.launch_episodes([], 0.55, FakeLaunch()), ([], 0.0))

  def test_no_heavy_imports_at_top(self):
    tree = ast.parse((pathlib.Path(le.__file__)).read_text())
    for node in tree.body:
      if isinstance(node, ast.Import):
        names = [a.name for a in node.names]
      elif isinstance(node, ast.ImportFrom):
        names = [node.module or ""]
      else:
        continue
      for n in names:
        self.assertNotIn("logreader", n)
        self.assertNotIn("launch_boost", n)


if __name__ == "__main__":
  unittest.main()
