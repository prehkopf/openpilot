import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "drive_report"))
import stop_launch_report as sl

ROOT = Path(__file__).resolve().parents[3]
MODEL = sl.Model([0.0, 1.0, 3.0], [0.0, 1.0, 1.0], False, 0.5)


def mk(t, v=0.0, a=0.0, standstill=False, hold=False, brake=False, gas=False, long_on=True, lcs="pid", accel=0.0, plan_a=0.0,
       exp=False, model=None, e2e=False):
  return sl.Row(t, v, a, standstill, hold, brake, gas, long_on, lcs, accel, plan_a, exp, model, e2e)


def fake_green_light(frames):
  """Stand-in for GreenLightLaunch: asks 1.0 and is active on any frame that has a model plan."""
  return [(1.0, bool(model_v)) for _standstill, _v, _e2e, _a, _stop, model_v, _model_a in frames]


def run(rows):
  return sl.analyze_rows(rows, green_light=fake_green_light)


def stop_rows(hz, stopping_s, lead_s=2.0):
  """Drive at 5 m/s, op long calls 'stopping' for stopping_s, standstill from t = lead_s + stopping_s."""
  t_stop = lead_s + stopping_s
  n = round((t_stop + 2.0) * hz)
  rows = []
  for i in range(n + 1):
    t = i / hz
    rows.append(mk(t, v=0.0 if t >= t_stop else 5.0, a=-0.5, standstill=t >= t_stop, lcs="stopping" if t >= lead_s else "pid"))
  return rows


class TestStops(unittest.TestCase):
  def test_empty_and_single(self):
    self.assertEqual(run([]), ([], [], []))
    self.assertEqual(run([mk(0.0)]), ([], [], []))
    self.assertEqual(sl.analyze_rows([]), ([], [], []))  # the default needs no green-light code for no rows

  def test_stopping_time_from_timestamps(self):
    for hz in (100, 50, 20):
      _, stops, _ = run(stop_rows(hz, 8.0))
      self.assertEqual(len(stops), 1, hz)
      self.assertAlmostEqual(stops[0][4], 8.0, places=6)  # not capped at 6 s

  def test_long_stopping_not_capped_and_short(self):
    _, stops, _ = run(stop_rows(100, 20.0))
    self.assertAlmostEqual(stops[0][4], 20.0, places=6)
    _, stops, _ = run(stop_rows(100, 0.5))
    self.assertAlmostEqual(stops[0][4], 0.5, places=6)

  def test_stopping_since_last_became_stopping(self):
    rows = stop_rows(50, 4.0)
    # an earlier stopping stretch, then pid again: only the last, unbroken one counts
    rows = [r._replace(lcs="pid" if 3.0 <= r.t < 3.5 else r.lcs) for r in rows]
    for i, r in enumerate(rows):
      if r.t < 0.5:
        rows[i] = r._replace(lcs="stopping")
    _, stops, _ = run(rows)
    self.assertAlmostEqual(stops[0][4], 6.0 - 3.5, places=6)

  def test_not_stopping_at_standstill_is_zero(self):
    rows = [r._replace(lcs="pid") for r in stop_rows(100, 3.0)]
    _, stops, _ = run(rows)
    self.assertEqual(stops[0][4], 0.0)

  def test_state_left_stopping_on_the_standstill_row(self):
    rows = stop_rows(100, 3.0)
    rows = [r._replace(lcs="starting" if r.standstill else r.lcs) for r in rows]
    _, stops, _ = run(rows)
    self.assertAlmostEqual(stops[0][4], 3.0, places=6)  # the run up to the row before standstill still started at 2.0

  def test_stop_needs_long_active_and_reads_brake_window(self):
    rows = [r._replace(long_on=False) for r in stop_rows(100, 3.0)]
    self.assertEqual(run(rows)[1], [])
    rows = stop_rows(100, 3.0)
    t_stop = 5.0
    near = [r._replace(brake=(t_stop - 1.4 < r.t < t_stop - 1.3)) for r in rows]
    self.assertTrue(run(near)[1][0][5])
    far = [r._replace(brake=(t_stop - 2.0 < r.t < t_stop - 1.8)) for r in rows]
    self.assertFalse(run(far)[1][0][5])

  def test_stop_decel_in_last_second_and_half(self):
    rows = [r._replace(a=-2.0 if r.t >= 4.0 else -0.5) for r in stop_rows(100, 3.0)]
    (stop,) = run(rows)[1]
    self.assertEqual(stop[1], -2.0)
    self.assertEqual(stop[2], -2.0)


class TestHold(unittest.TestCase):
  def test_rising_edge_counted_once(self):
    rows = [mk(i * 0.1, hold=3 <= i < 20, standstill=i >= 3, brake=i == 3) for i in range(30)]
    rows += [mk(3.0 + i * 0.1, hold=i < 5, long_on=False) for i in range(1, 10)]
    holds, _, _ = run(rows)
    self.assertEqual(len(holds), 2)
    self.assertAlmostEqual(holds[0][0], 0.3)
    self.assertEqual(holds[0][1:], (True, True, True))  # op long on, brake pressed, standstill
    self.assertFalse(holds[1][1])  # op long off at the second edge

  def test_hold_already_on_at_first_row_is_not_an_edge(self):
    holds, _, _ = run([mk(i * 0.1, hold=True) for i in range(10)])
    self.assertEqual(holds, [])


def launch_rows(hz=100, gas=False, model=None, long_on=True):
  rows = []
  for i in range(int(6 * hz) + 1):
    t = i / hz
    moving = t >= 2.0
    rows.append(mk(t, v=0.0 if not moving else (t - 2.0) * 1.0, a=1.0 if moving else 0.0, standstill=not moving, long_on=long_on,
                   gas=gas and 2.5 <= t < 2.6, accel=1.5 if moving else 0.0, plan_a=0.2, model=model))
  return rows


class TestLaunches(unittest.TestCase):
  def test_launch_numbers(self):
    _, _, launches = run(launch_rows(model=MODEL))
    (la,) = launches
    self.assertAlmostEqual(la[0], 2.0, places=6)
    self.assertAlmostEqual(la[1], 1.0)  # mean aEgo over the 3 s
    self.assertAlmostEqual(la[2], 1.5)
    self.assertAlmostEqual(la[3], 1.5)
    self.assertAlmostEqual(la[4], 3.0 * 2.237, places=2)  # speed 3 s after leaving standstill
    self.assertFalse(la[5])
    self.assertEqual(la[6], 1.0)  # green-light ask, from the stand-in
    self.assertAlmostEqual(la[7], 0.2)

  def test_gas_used(self):
    _, _, launches = run(launch_rows(gas=True, model=MODEL))
    self.assertTrue(launches[0][5])
    _, _, launches = run(launch_rows(gas=False, model=MODEL))
    self.assertFalse(launches[0][5])

  def test_gas_after_window_not_counted(self):
    rows = [r._replace(gas=r.t >= 5.5) for r in launch_rows(model=MODEL)]
    self.assertFalse(run(rows)[2][0][5])

  def test_no_model_rows_gives_none(self):
    _, _, launches = run(launch_rows(model=None))
    (la,) = launches
    self.assertIsNone(la[6])  # green-light would ask: nothing to ask from
    self.assertIsNone(la[7])  # plan before: no model rows

  def test_same_launch_at_50_hz(self):
    a = run(launch_rows(100, model=MODEL))[2][0]
    b = run(launch_rows(50, model=MODEL))[2][0]
    for x, y in zip(a, b, strict=True):
      if isinstance(x, float):
        self.assertAlmostEqual(x, y, places=1)
      else:
        self.assertEqual(x, y)

  def test_launch_needs_long_active(self):
    self.assertEqual(run(launch_rows(model=MODEL, long_on=False))[2], [])

  def test_window_is_time_based_not_rows(self):
    # 400 Hz would run out of a 400-row window long before 3 s are read
    la = run(launch_rows(400, model=MODEL))[2][0]
    self.assertAlmostEqual(la[4], 3.0 * 2.237, places=2)


class TestDocs(unittest.TestCase):
  def test_docs_and_prepush(self):
    self.assertIn("tools/ody/tests", (ROOT / "tools/ody/prepush.sh").read_text())
    self.assertIn("drive_report/stop_launch_report.py", (ROOT / "tools/ody/README.md").read_text())


if __name__ == "__main__":
  unittest.main()
