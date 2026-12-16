import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "drive_report"))
import steer_cap_report as sc

ROOT = Path(__file__).resolve().parents[3]
V40 = 40.0 / 2.237  # m/s


def mk(t, mph=40.0, tq=1000.0, err=0.0, temp=False, perm=False, route="r", eng=True):
  return sc.Row(route, t, mph, tq, err, temp, perm, eng)


def grid(seconds, hz, **kw):
  """Rows at hz from t=0 to t=seconds inclusive; any kw may be a function of t."""
  n = round(seconds * hz)
  return [mk(i / hz, **{k: (v(i / hz) if callable(v) else v) for k, v in kw.items()}) for i in range(n + 1)]


def msg(which, t, **fields):
  return types.SimpleNamespace(which=lambda: which, logMonoTime=int(t * 1e9), **{which: types.SimpleNamespace(**fields)})


def car_log(seconds, hz, fault, torque=1000.0, drop_lat_on_fault=True, skip_first_car=False):
  """What controlsd logs each cycle: carState, carControl, controlsState, carOutput. A steer fault drops latActive."""
  out = []
  for i in range(round(seconds * hz) + 1):
    t = i / hz
    f = fault(t)
    if not (skip_first_car and i == 0):
      out.append(msg("carState", t, vEgo=V40, steeringPressed=False, steerFaultTemporary=f, steerFaultPermanent=False))
    out.append(msg("carControl", t, latActive=not (f and drop_lat_on_fault)))
    out.append(msg("controlsState", t, desiredCurvature=0.0, curvature=0.0))
    out.append(msg("carOutput", t, actuatorsOutput=types.SimpleNamespace(torqueOutputCan=torque)))
  return out


def run_read_seg(log, route="rA"):
  fake = types.ModuleType("openpilot.tools.lib.logreader")
  fake.LogReader = lambda fn: iter(log)
  mods = {"openpilot": types.ModuleType("openpilot"), "openpilot.tools": types.ModuleType("openpilot.tools"),
          "openpilot.tools.lib": types.ModuleType("openpilot.tools.lib"), "openpilot.tools.lib.logreader": fake}
  with mock.patch.dict(sys.modules, mods):
    return sc.read_seg("x/rlog.zst", route)


class TestSteerCapReport(unittest.TestCase):
  def test_empty(self):
    s = sc.summarize([])
    self.assertEqual(s["seconds"], 0.0)
    self.assertEqual(list(s["bands"]), ["<34 mph", "34-55", "55-74", ">74 mph"])
    for b in s["bands"].values():
      self.assertEqual((b["seconds"], b["at_cap_s"], b["above_s"], b["err_median"], b["err_max"]), (0.0, 0.0, 0.0, None, None))
      for k in ("temp", "perm"):
        self.assertEqual(b[k], {"episodes": 0, "seconds": 0.0, "after_cap": 0})
    self.assertEqual(sc.format_report(s), [])

  def test_band_edges(self):
    rows = [mk(i * 0.01, m) for i, m in enumerate([33.9, 34, 54.9, 55, 73.9, 74, 74.0])]
    b = sc.summarize(rows)["bands"]
    self.assertAlmostEqual(b["<34 mph"]["seconds"], 0.01)
    self.assertAlmostEqual(b["34-55"]["seconds"], 0.02)
    self.assertAlmostEqual(b["55-74"]["seconds"], 0.02)
    self.assertAlmostEqual(b[">74 mph"]["seconds"], 0.01)  # the last row has nothing after it and counts 0
    b = sc.summarize([mk(0, 250), mk(0.01, 250)])["bands"]
    self.assertAlmostEqual(b[">74 mph"]["seconds"], 0.01)

  def test_gap_counts_at_most_cap(self):
    rows = [mk(0.0), mk(0.01), mk(5.01), mk(5.02)]
    self.assertAlmostEqual(sc.summarize(rows)["seconds"], 0.01 + sc.GAP + 0.01)
    rows = [mk(0.0, tq=2560), mk(5.0, tq=2560)]  # a 5 s hole between two capped rows is not 5 s at the cap
    self.assertAlmostEqual(sc.summarize(rows)["bands"]["34-55"]["at_cap_s"], sc.GAP)

  def test_same_time_at_100_and_50_hz(self):
    for hz in (100, 50):
      s = sc.summarize(grid(10, hz, tq=2560))
      b = s["bands"]["34-55"]
      self.assertAlmostEqual(s["seconds"], 10.0)
      self.assertAlmostEqual(b["at_cap_s"], 10.0)
      self.assertEqual(b["above_s"], 0.0)

  def test_cap_window_and_opened_are_separate(self):
    tqs = [2544, 2545, 2560, 2575, 2576, 3840, 1000]
    rows = [mk(i * 0.01, tq=tq, err=-float(i)) for i, tq in enumerate(tqs)]
    b = sc.summarize(rows)["bands"]["34-55"]
    self.assertAlmostEqual(b["at_cap_s"], 0.03)  # 2545, 2560, 2575
    self.assertAlmostEqual(b["above_s"], 0.02)  # 2576, 3840
    self.assertAlmostEqual(b["seconds"], 0.06)
    self.assertEqual((b["err_median"], b["err_max"]), (2.0, 3.0))  # abs error of rows 1, 2, 3

  def test_steer_faults_in_seconds_and_episodes(self):
    rows = grid(10, 100, temp=lambda t: 3.0 <= t < 6.0, perm=lambda t: 8.0 <= t < 8.5)
    b = sc.summarize(rows)["bands"]["34-55"]
    self.assertEqual(b["temp"]["episodes"], 1)
    self.assertAlmostEqual(b["temp"]["seconds"], 3.0)
    self.assertEqual(b["perm"]["episodes"], 1)
    self.assertAlmostEqual(b["perm"]["seconds"], 0.5)
    self.assertEqual((b["temp"]["after_cap"], b["perm"]["after_cap"]), (0, 0))

  def test_fault_next_to_capped_stretch_is_flagged(self):
    for hz in (100, 50):
      rows = grid(12, hz, tq=lambda t: 2560 if 6.0 <= t < 7.0 else 800,
                  temp=lambda t: 7.5 <= t < 7.7 or 11.0 <= t < 11.2)
      b = sc.summarize(rows)["bands"]["34-55"]
      self.assertEqual(b["temp"]["episodes"], 2)
      self.assertEqual(b["temp"]["after_cap"], 1)  # the one at 7.5 s, not the one at 11 s
      self.assertAlmostEqual(b["temp"]["seconds"], 0.4)

  def test_fault_at_or_above_cap_includes_opened(self):
    rows = grid(3, 100, tq=lambda t: 3000 if 1.0 <= t < 1.5 else 100, perm=lambda t: t >= 1.9)
    b = sc.summarize(rows)["bands"]["34-55"]
    self.assertEqual(b["perm"]["after_cap"], 1)
    self.assertEqual(b["perm"]["episodes"], 1)

  def test_fault_episode_splits_over_a_gap_and_goes_to_start_band(self):
    rows = [mk(0.0, mph=20, temp=True), mk(0.01, mph=20, temp=True), mk(3.0, mph=60, temp=True), mk(3.01, mph=60, temp=True),
            mk(3.02, mph=60)]
    b = sc.summarize(rows)["bands"]
    self.assertEqual(b["<34 mph"]["temp"]["episodes"], 1)
    self.assertEqual(b["55-74"]["temp"]["episodes"], 1)
    self.assertAlmostEqual(b["<34 mph"]["temp"]["seconds"], 0.01 + sc.GAP)
    self.assertAlmostEqual(b["55-74"]["temp"]["seconds"], 0.02)

  def test_routes_with_overlapping_timestamps_do_not_mix(self):
    # logMonoTime restarts at every boot: route A at the cap and route B far below it, same timestamps.
    a = grid(10, 100, tq=2560, route="A")
    b = grid(10, 100, tq=100, route="B")
    inter = [r for pair in zip(a, b, strict=True) for r in pair]  # time-interleaved, as the old global sort made them
    for rows in (a + b, inter, b + a):
      s = sc.summarize(rows)
      self.assertAlmostEqual(s["seconds"], 20.0)
      self.assertAlmostEqual(s["bands"]["34-55"]["at_cap_s"], 10.0)
      self.assertAlmostEqual(sc.durations(sc.ordered(rows))[1000], 0.0)  # last row of the first route counts 0

  def test_fault_episodes_and_lookback_stop_at_a_route_change(self):
    # A ends with a fault at t=5.0; B starts with the same fault at t=5.01: two episodes, not one.
    a = [mk(i / 100, temp=i >= 495, route="A") for i in range(501)]
    b = [mk(5.01 + i / 100, temp=True, route="B") for i in range(100)] + [mk(6.01, route="B")]
    eps = sc.fault_episodes(a + b, "temp")
    self.assertEqual(len(eps), 2)
    self.assertAlmostEqual(eps[0]["seconds"], 0.05)  # 4.95 .. 5.00, the last row of A counts 0
    self.assertAlmostEqual(eps[1]["seconds"], 1.0)
    # A sat at the cap just before t=10.0; B has a fault at 10.2 with nothing at the cap: not "after the cap"
    a = grid(10, 100, tq=lambda t: 2560 if t >= 9.5 else 100, route="A")
    b = [mk(10.0 + i / 100, tq=100, temp=i >= 20, route="B") for i in range(41)]
    eps = sc.fault_episodes(a + b, "temp")
    self.assertEqual([e["after_cap"] for e in eps], [False])
    # same time stamps in the same route are after the cap
    b2 = [mk(10.0 + i / 100, tq=100, temp=i >= 20, route="A") for i in range(1, 41)]
    self.assertEqual([e["after_cap"] for e in sc.fault_episodes(a + b2, "temp")], [True])

  def test_fault_rows_that_are_not_engaged_still_count_but_not_in_the_torque_numbers(self):
    # a steer fault drops latActive (controlsd.py): rows 3.0 to 6.0 are flagged and not engaged
    rows = grid(10, 100, tq=lambda t: 2560 if t < 3.0 else 0, temp=lambda t: 3.0 <= t < 6.0)
    rows = [r._replace(eng=not r.temp) for r in rows if r.t < 6.01]  # the log ends 0.01 s after the fault
    s = sc.summarize(rows)
    b = s["bands"]["34-55"]
    self.assertEqual(b["temp"]["episodes"], 1)
    self.assertAlmostEqual(b["temp"]["seconds"], 3.0)
    self.assertEqual(b["temp"]["after_cap"], 1)  # engaged at the cap right before it
    self.assertAlmostEqual(s["seconds"], 3.04)  # only engaged rows count as steering time: 2.99 s + the hole as GAP
    self.assertAlmostEqual(b["at_cap_s"], s["seconds"])

  def test_read_seg_sees_the_whole_fault_although_latactive_drops(self):
    rows = run_read_seg(car_log(10, 100, fault=lambda t: 3.0 <= t < 6.0, torque=2560))
    self.assertEqual({r.route for r in rows}, {"rA"})
    self.assertEqual(sum(r.temp for r in rows), 300)
    self.assertEqual(sum(r.eng for r in rows), 701)  # 0 to 3 s and 6 to 10 s; the fault frames carry eng False
    self.assertTrue(all(not r.eng for r in rows if r.temp))
    s = sc.summarize(rows)
    b = s["bands"]["34-55"]
    self.assertEqual(b["temp"]["episodes"], 1)
    self.assertAlmostEqual(b["temp"]["seconds"], 3.0)
    self.assertEqual(b["perm"]["episodes"], 0)
    self.assertEqual(b["temp"]["after_cap"], 1)
    self.assertAlmostEqual(b["at_cap_s"], 7.04)  # 2.99 s + the 3 s hole counted as GAP (0.05) + 4.0 s
    self.assertAlmostEqual(s["seconds"], 7.04)

  def test_read_seg_keeps_the_old_filter_for_torque_rows(self):
    log = car_log(2, 100, fault=lambda t: False, torque=2560)
    for m in log:  # hands on from t=1.0 on
      if m.which() == "carState" and m.logMonoTime >= 1e9:
        m.carState.steeringPressed = True
    rows = run_read_seg(log)
    self.assertTrue(all(r.eng for r in rows))
    self.assertEqual(len(rows), 100)
    self.assertAlmostEqual(sc.summarize(rows)["bands"]["34-55"]["at_cap_s"], 0.99, places=2)

  def test_read_seg_ignores_frames_before_the_first_carstate(self):
    log = car_log(1, 100, fault=lambda t: False, skip_first_car=True)
    self.assertEqual(len(run_read_seg(log)), 100)  # the first carOutput has no speed or fault flags yet

  def test_format_report(self):
    rows = grid(2, 100, tq=2560, err=0.5, temp=lambda t: t >= 1.5)
    lines = sc.format_report(sc.summarize(rows))
    self.assertEqual(len(lines), 2)  # only the 34-55 band has data
    self.assertIn("34-55", lines[0])
    self.assertIn("at 2560 cap", lines[0])
    self.assertIn("temporary 1 ep", lines[1])
    self.assertIn("permanent 0 ep", lines[1])

  def test_docs_and_prepush(self):
    self.assertIn("tools/ody/tests", (ROOT / "tools/ody/prepush.sh").read_text())
    self.assertIn("drive_report/steer_cap_report.py", (ROOT / "tools/ody/README.md").read_text())


if __name__ == "__main__":
  unittest.main()
