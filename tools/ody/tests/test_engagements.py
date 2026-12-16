import contextlib
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "drive_report"))
import engagements as eng


def make(n, changes, active):
  """Synthetic extract: 1 Hz heartbeat 0..n plus change messages; active(name_time) -> list of event names."""
  times = sorted(set([float(i) for i in range(n + 1)] + list(changes)))
  ev = []
  for t in times:
    for name in active(t):
      ev.append([t, name] + [False] * 10)
  return {"ev": ev, "evt": list(times)}


def steady():
  return make(100, [10.3, 70.3], lambda t: ["fcw"] if 10.3 <= t < 70.3 else [])


class TestEngagements(unittest.TestCase):
  def test_steady_60s(self):
    eps, fallback = eng.event_episodes(steady())
    self.assertFalse(fallback)
    self.assertEqual(len(eps["fcw"]), 1)
    s, e = eps["fcw"][0]
    self.assertEqual(s, 10.3)
    self.assertEqual(e, 70.3)
    self.assertAlmostEqual(e - s, 60.0, places=6)

  def test_two_short_episodes(self):
    def active(t):
      return ["fcw"] if (10.5 <= t < 15.5 or 45.5 <= t < 50.5) else []
    D = make(100, [10.5, 15.5, 45.5, 50.5], active)
    eps, _ = eng.event_episodes(D)
    self.assertEqual(len(eps["fcw"]), 2)
    self.assertAlmostEqual(sum(e - s for s, e in eps["fcw"]), 10.0, places=6)

  def test_active_at_end(self):
    D = make(20, [12.5], lambda t: ["fcw"] if t >= 12.5 else [])
    eps, _ = eng.event_episodes(D)
    self.assertEqual(len(eps["fcw"]), 1)
    self.assertEqual(eps["fcw"][0], (12.5, 20.0))

  def test_old_format_fallback(self):
    D = steady()
    del D["evt"]
    eps, fallback = eng.event_episodes(D)
    self.assertTrue(fallback)
    self.assertEqual(len(eps["fcw"]), 1)
    s, e = eps["fcw"][0]
    self.assertAlmostEqual(e - s, 59.7, places=6)
    self.assertEqual((s, e), (10.3, 70.0))
    rows = [[float(t), "x"] + [False] * 10 for t in list(range(6)) + list(range(20, 26))]
    eps, fallback = eng.event_episodes({"ev": rows})
    self.assertTrue(fallback)
    self.assertEqual(len(eps["x"]), 2)

  def test_summary_lines(self):
    old = steady()
    del old["evt"]
    self.assertIn("old extract", eng.event_summary(old)[0])
    lines = eng.event_summary(steady())
    self.assertFalse(any("old extract" in line for line in lines))
    self.assertEqual(len(lines), 1)
    self.assertIn("episodes 1", lines[0])
    self.assertIn("longest", lines[0])
    self.assertEqual(eng.event_summary({"ev": [], "evt": []}), [])


def cs_row(t, v=20.0, brake=False):
  return [t, v, 0.0, False, brake, False, 0.0, 0.0, 100.0, True, True, False, False, False, False, "drive", 0]


def sd_row(t, enabled):
  return [t, "enabled" if enabled else "disabled", enabled, False, "standard", "", ""]


def cc_row(t, lat, lon):
  return [t, lat or lon, lat, lon, 0.0, 0.0, "pid", 0.0]


def ps_row(t, tx):
  return [t, True, 0, tx, "faultNone", "hondaBosch", 0, True]


def grid(n10):
  return [i / 10 for i in range(n10 + 1)]


class TestTxBlocks(unittest.TestCase):
  def test_engage_edge(self):
    D = {
      "sd": [sd_row(t, t >= 10.0) for t in grid(300)],
      "ps": [ps_row(t, 3 if t > 10.3 else 0) for t in grid(300)],
    }
    eps = eng.tx_block_episodes(D)
    self.assertEqual(len(eps), 1)
    self.assertEqual(eps[0]["added"], 3)
    self.assertTrue(eps[0]["edge"])
    self.assertEqual(eps[0]["edge_t"], 10.0)

  def test_mid_engagement_away(self):
    D = {
      "sd": [sd_row(t, 10.0 <= t < 60.0) for t in grid(700)],
      "ps": [ps_row(t, 2 if t >= 30.0 else 0) for t in grid(700)],
      "cs": [cs_row(t) for t in grid(700)],
    }
    eps = eng.tx_block_episodes(D)
    self.assertEqual(len(eps), 1)
    self.assertFalse(eps[0]["edge"])
    lines = eng.tx_block_summary(D)
    self.assertEqual(lines[-1], "  1 episodes, 1 away from edges")
    self.assertIn("AWAY", lines[0])

  def test_cc_edge(self):
    D = {
      "sd": [sd_row(t, True) for t in grid(400)],
      "cc": [cc_row(t, t >= 20.0, False) for t in grid(400)],
      "ps": [ps_row(t, 1 if t >= 20.5 else 0) for t in grid(400)],
    }
    eps = eng.tx_block_episodes(D)
    self.assertEqual(len(eps), 1)
    self.assertTrue(eps[0]["edge"])

  def test_reset_no_false_episode(self):
    def val(t):
      if t < 20.0:
        return 0
      if t < 40.0:
        return 5
      if t < 50.0:
        return 0
      return 2
    D = {"ps": [ps_row(t, val(t)) for t in grid(700)]}
    eps = eng.tx_block_episodes(D)
    self.assertEqual([e["added"] for e in eps], [5, 2])
    self.assertFalse(any(35.0 < e["start"] < 45.0 for e in eps))
    self.assertTrue(all(e["added"] > 0 for e in eps))

  def test_first_row_nonzero_baseline(self):
    D = {"ps": [ps_row(t, 7) for t in grid(100)]}
    self.assertEqual(eng.tx_block_episodes(D), [])

  def test_two_pandas_same_t(self):
    ps = []
    for t in grid(300):
      ps.append(ps_row(t, 0))
      ps.append(ps_row(t, 101 if t >= 15.0 else 100))
    eps = eng.tx_block_episodes({"ps": ps})
    self.assertEqual(len(eps), 1)
    self.assertEqual(eps[0]["added"], 1)

  def test_no_ps(self):
    self.assertEqual(eng.tx_block_summary({}), [])
    self.assertEqual(eng.tx_block_summary({"ps": [], "sd": [], "cc": [], "cs": []}), [])
    self.assertEqual(eng.tx_block_episodes({}), [])

  def _full(self, extra_brake=None):
    def brake(t):
      return 18.0 <= t <= 18.4 or (extra_brake is not None and abs(t - extra_brake) < 1e-9)
    def on(i):
      return 50 <= i < 200

    return {
      "cs": [cs_row(i / 20, brake=brake(i / 20)) for i in range(601)],
      "sd": [sd_row(i / 10, on(i)) for i in range(301)],
      "cc": [cc_row(i / 10, on(i), on(i)) for i in range(301)],
      "ps": [ps_row(i / 10, 4 if i >= 120 else 0) for i in range(301)],
      "ev": [], "evt": [], "err": [], "logs": [],
    }

  def _run(self, D):
    with tempfile.TemporaryDirectory() as d:
      path = os.path.join(d, "x.json")
      with open(path, "w") as f:
        json.dump(D, f)
      buf = io.StringIO()
      with contextlib.redirect_stdout(buf):
        eng.main(path)
    return buf.getvalue()

  def test_main_window_and_section(self):
    out = self._run(self._full())
    self.assertIn("== panda TX blocks ==", out)
    self.assertIn("brake=False", out)
    self.assertIn("1 episodes, 1 away from edges", out)
    out = self._run(self._full(extra_brake=19.5))
    self.assertIn("brake=True", out)


def cs_full(t, v=20.0, gas=False, brake=False, vcruise=100.0, temp=False, perm=False, acc=False):
  return [t, v, 0.0, gas, brake, False, 0.0, 0.0, vcruise, True, True, False, temp, perm, acc, "drive", 0]


def pedal_drive(hz, brake_at=None, gas_at=None, end=30):
  """Engaged from 10 s to 20 s; a 0.05 s brake or gas press starting at brake_at / gas_at."""
  def press(t, at):
    return at is not None and at <= t < at + 0.05
  return {
    "cs": [cs_full(i / hz, brake=press(i / hz, brake_at), gas=press(i / hz, gas_at)) for i in range(end * hz + 1)],
    "sd": [sd_row(i / 10, 10.0 <= i / 10 < 20.0) for i in range(end * 10 + 1)],
    "ev": [], "evt": [], "err": [], "logs": [],
  }


class TestEngagementList(unittest.TestCase):
  def test_brake_before_disengage_by_time_at_both_rates(self):
    for hz in (100, 50):
      (_, dis) = eng.engagement_list(pedal_drive(hz, brake_at=19.6))["events"]
      self.assertEqual(dis["kind"], "disengage")
      self.assertTrue(dis["brake"], hz)  # 0.4 s before
      self.assertFalse(dis["gas"], hz)
      (_, dis) = eng.engagement_list(pedal_drive(hz, brake_at=19.3))["events"]
      self.assertFalse(dis["brake"], hz)  # 0.7 s before
      (_, dis) = eng.engagement_list(pedal_drive(hz, brake_at=20.02))["events"]
      self.assertTrue(dis["brake"], hz)  # just after: the press that ends the engagement
      (_, dis) = eng.engagement_list(pedal_drive(hz, brake_at=20.2))["events"]
      self.assertFalse(dis["brake"], hz)

  def test_gas_flagged(self):
    (_, dis) = eng.engagement_list(pedal_drive(100, gas_at=19.8))["events"]
    self.assertTrue(dis["gas"])
    self.assertFalse(dis["brake"])

  def test_set_speed_offsets(self):
    D = pedal_drive(100)
    D["cs"] = [cs_full(r[0], vcruise=50.0 if r[0] < 10.3 else (80.0 if r[0] < 11.8 else 100.0)) for r in D["cs"]]
    (en, dis) = eng.engagement_list(D)["events"]
    self.assertEqual(en["kind"], "engage")
    self.assertEqual(en["t"], 10.0)
    self.assertAlmostEqual(en["mph"], 20.0 * 2.23694)
    self.assertAlmostEqual(en["set_mph_0_5"], 80.0 * 0.621371)  # read at 10.5 s
    self.assertAlmostEqual(en["set_mph_2"], 100.0 * 0.621371)  # read at 12.0 s
    self.assertEqual(dis["t"], 20.0)

  def test_events_near_disengage(self):
    D = pedal_drive(100)
    only_user = [19.9, "pedalPressed"] + [False, False, False, True] + [False] * 6
    only_warning = [19.95, "someWarning"] + [False, False, True] + [False] * 7
    too_early = [19.0, "early"] + [False, False, False, True] + [False] * 6
    D["ev"] = [too_early, only_user, only_warning]
    (_, dis) = eng.engagement_list(D)["events"]
    self.assertEqual(dis["events"], ["pedalPressed"])

  def test_engaged_time(self):
    D = pedal_drive(100)
    out = eng.engagement_list(D)
    self.assertAlmostEqual(out["engaged_s"], 10.0)
    self.assertAlmostEqual(out["total_s"], 30.0)

  def test_drive_ends_engaged_counts_to_the_end(self):
    D = pedal_drive(100)
    D["sd"] = [sd_row(i / 10, i / 10 >= 5.0) for i in range(301)]
    out = eng.engagement_list(D)
    self.assertEqual([e["kind"] for e in out["events"]], ["engage"])
    self.assertAlmostEqual(out["engaged_s"], 25.0)
    D["sd"] = [sd_row(i / 10, 5.0 <= i / 10 < 8.0 or i / 10 >= 12.0) for i in range(301)]
    self.assertAlmostEqual(eng.engagement_list(D)["engaged_s"], 3.0 + 18.0)

  def test_no_engagements(self):
    D = pedal_drive(50)
    D["sd"] = [sd_row(i / 10, False) for i in range(301)]
    out = eng.engagement_list(D)
    self.assertEqual((out["events"], out["engaged_s"]), ([], 0.0))


class TestFaultSummary(unittest.TestCase):
  def test_three_second_run_at_both_rates(self):
    for hz in (100, 50):
      D = {"cs": [cs_full(i / hz, temp=5.0 <= i / hz < 8.0) for i in range(10 * hz + 1)]}
      f = eng.fault_summary(D)
      self.assertEqual(f["steerFaultTemporary"]["episodes"], 1, hz)
      self.assertAlmostEqual(f["steerFaultTemporary"]["seconds"], 3.0, places=6)
      self.assertEqual(f["steerFaultPermanent"], {"seconds": 0.0, "episodes": 0})
      self.assertEqual(f["accFaulted"], {"seconds": 0.0, "episodes": 0})

  def test_two_episodes_and_flags_are_separate(self):
    D = {"cs": [cs_full(i / 100, perm=100 <= i < 150 or 300 <= i < 310, acc=i >= 900) for i in range(1001)]}
    f = eng.fault_summary(D)
    self.assertEqual(f["steerFaultPermanent"]["episodes"], 2)
    self.assertAlmostEqual(f["steerFaultPermanent"]["seconds"], 0.6)
    self.assertEqual(f["accFaulted"]["episodes"], 1)
    self.assertAlmostEqual(f["accFaulted"]["seconds"], 1.0)  # 101 flagged rows; the last has no next row to count
    self.assertEqual(f["steerFaultTemporary"]["episodes"], 0)

  def test_hole_in_the_log_is_not_fault_time(self):
    D = {"cs": [cs_full(t, temp=True) for t in (0.0, 0.01, 0.02, 60.0, 60.01)] + [cs_full(60.02)]}
    f = eng.fault_summary(D)["steerFaultTemporary"]
    self.assertEqual(f["episodes"], 2)
    self.assertAlmostEqual(f["seconds"], 0.01 + 0.01 + eng.FAULT_GAP + 0.01 + 0.01)

  def test_empty(self):
    f = eng.fault_summary({"cs": []})
    self.assertEqual(set(f), {"steerFaultTemporary", "steerFaultPermanent", "accFaulted"})
    self.assertTrue(all(v == {"seconds": 0.0, "episodes": 0} for v in f.values()))
    self.assertEqual(eng.fault_summary({})["accFaulted"]["episodes"], 0)


class TestMainOutput(unittest.TestCase):
  def test_main_prints_from_the_pure_functions(self):
    D = pedal_drive(50, brake_at=19.6)
    D["cs"] = [cs_full(r[0], brake=r[4], temp=5.0 <= r[0] < 8.0) for r in D["cs"]]
    with tempfile.TemporaryDirectory() as d:
      path = os.path.join(d, "x.json")
      with open(path, "w") as f:
        json.dump(D, f)
      buf = io.StringIO()
      with contextlib.redirect_stdout(buf):
        eng.main(path)
    out = buf.getvalue()
    self.assertIn("steerFaultTemporary 3.0 s (1 episodes)", out)
    self.assertIn("steerFaultPermanent 0.0 s (0 episodes)", out)
    self.assertIn("ENGAGE  t= 0.17m speed  44.7 mph", out)
    self.assertIn("DISENG  t= 0.33m speed  44.7 mph  brake=True gas=False events=[]", out)
    self.assertIn("engaged 0.2 of 0.5 min (33%)", out)


if __name__ == "__main__":
  unittest.main()
