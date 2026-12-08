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


if __name__ == "__main__":
  unittest.main()
