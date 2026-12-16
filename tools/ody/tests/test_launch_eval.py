import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "drive_report"))
import launch_eval as le  # importable without the log tooling: LogReader is imported lazily

DT = 0.05


class FakeLauncher:
  """Active on rows whose index is in `active_idx`; stands in for GreenLightLaunch so no openpilot build is needed."""
  def __init__(self, active_idx):
    self.active_idx = set(active_idx)
    self.n = 0
    self.active = False

  def update(self, standstill, v_ego, is_e2e, a_e2e, should_stop, model_v, model_a, action_t):
    self.active = self.n in self.active_idx
    self.n += 1
    return a_e2e + 0.5 if self.active else a_e2e


def row(t, long_on=True, v=0.0, gas=False, a_e2e=0.4, plan_a=0.3, lead=None):
  # (t, standstill, v, a, gas, e2e, long_on, a_e2e, should_stop, model_v, model_a, plan_a, lead, cmd)
  return (t, v == 0.0, v, 0.0, gas, True, long_on, a_e2e, False, [], [], plan_a, lead, 0.0)


def rows_at(times, **kw):
  return [row(t, **kw) for t in times]


class TestLaunchEpisodes(unittest.TestCase):
  def test_empty(self):
    self.assertEqual(le.launch_episodes([], le.ACTION_T, launcher=FakeLauncher([])), [])

  def test_duration_from_timestamps_with_dropped_frames(self):
    # frames at 20 Hz, then a 0.5 s hole (10 frames lost) in the middle of the launch
    times = [i * DT for i in range(10)] + [0.45 + 0.5 + i * DT for i in range(10)]
    rows = rows_at(times)
    eps = le.launch_episodes(rows, le.ACTION_T, "r1", FakeLauncher(range(len(rows))))
    self.assertEqual(len(eps), 1)
    e = eps[0]
    self.assertEqual(len(e["asks"]), 20)
    self.assertAlmostEqual(e["dur"], times[-1] - times[0], places=9)
    self.assertAlmostEqual(e["dur"], 1.4, places=9)
    self.assertGreater(e["dur"], 20 * DT + 0.3)  # the old frame-count answer (1.0 s) is wrong
    self.assertEqual(e["route"], "r1")

  def test_long_off_gives_no_episode(self):
    rows = rows_at([i * DT for i in range(20)], long_on=False)
    self.assertEqual(le.launch_episodes(rows, le.ACTION_T, launcher=FakeLauncher(range(20))), [])

  def test_two_launches_two_episodes(self):
    times = [i * DT for i in range(60)]
    rows = rows_at(times)
    active = list(range(5, 15)) + list(range(40, 50))
    eps = le.launch_episodes(rows, le.ACTION_T, launcher=FakeLauncher(active))
    self.assertEqual(len(eps), 2)
    self.assertAlmostEqual(eps[0]["t"], 5 * DT)
    self.assertAlmostEqual(eps[0]["dur"], 9 * DT)
    self.assertEqual(eps[0]["i0"], 5)
    self.assertAlmostEqual(eps[1]["t"], 40 * DT)
    self.assertAlmostEqual(eps[1]["dur"], 9 * DT)
    self.assertEqual(eps[1]["i0"], 40)

  def test_open_episode_closed_at_route_end(self):
    rows = rows_at([i * DT for i in range(30)])
    eps = le.launch_episodes(rows, le.ACTION_T, launcher=FakeLauncher(range(20, 30)))
    self.assertEqual(len(eps), 1)
    self.assertAlmostEqual(eps[0]["t_abs"], 20 * DT)
    self.assertAlmostEqual(eps[0]["t_end_abs"], 29 * DT)
    self.assertAlmostEqual(eps[0]["dur"], 9 * DT)

  def test_episode_fields(self):
    times = [i * DT for i in range(10)]
    rows = [row(times[i], v=0.1 * i if i else 0.0, gas=(i == 6), a_e2e=0.1 * i, plan_a=0.2, lead=(12.0, 3.0) if i == 2 else None)
            for i in range(10)]
    eps = le.launch_episodes(rows, le.ACTION_T, launcher=FakeLauncher(range(2, 9)))
    e = eps[0]
    self.assertEqual(e["lead"], (12.0, 3.0))  # lead at the start of the episode
    self.assertTrue(e["gas"])
    self.assertAlmostEqual(e["v_end"], 0.8)
    self.assertAlmostEqual(max(e["e2e"]), 0.8)
    self.assertAlmostEqual(max(e["asks"]), 1.3)
    self.assertAlmostEqual(e["t"], 2 * DT)  # relative to the first row

  def test_time_offset_does_not_matter(self):
    base = [i * DT for i in range(20)]
    a = le.launch_episodes(rows_at(base), le.ACTION_T, launcher=FakeLauncher(range(5, 15)))
    b = le.launch_episodes(rows_at([1e6 + t for t in base]), le.ACTION_T, launcher=FakeLauncher(range(5, 15)))
    self.assertAlmostEqual(a[0]["dur"], b[0]["dur"], places=4)
    self.assertAlmostEqual(a[0]["t"], b[0]["t"], places=4)


class TestImport(unittest.TestCase):
  def test_log_tooling_is_lazy(self):
    root = pathlib.Path(__file__).resolve().parents[1] / "drive_report" / "launch_eval.py"
    top = [ln for ln in root.read_text(encoding="utf-8").splitlines() if not ln.startswith((" ", "\t")) and ln.startswith(("import ", "from "))]
    self.assertFalse([ln for ln in top if "logreader" in ln or "launch_boost" in ln], top)


if __name__ == "__main__":
  unittest.main()
