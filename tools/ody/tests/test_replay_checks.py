import pathlib
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import replay_checks as rc
ROOT = pathlib.Path(__file__).resolve().parents[3]


def good_procs():
  return [
    rc.ProcResult("card", valid=True, counts={"carState": 10, "sendcan": 5}),
    rc.ProcResult("controlsd", valid=True, counts={"carControl": 10}),
    rc.ProcResult("plannerd", valid=True, counts={"longitudinalPlan": 5}),
    rc.ProcResult("selfdrived", valid=True, counts={"selfdriveState": 10, "onroadEvents": 10}),
  ]


def run(procs=None, fp="HONDA_ODYSSEY_5G_MMR", safety=(("hondaBosch", 259),), sendcan=3, **kw):
  return rc.segment_failures(procs if procs is not None else good_procs(), fp, list(safety), sendcan, **kw)


class TestPaceCan(unittest.TestCase):
  def test_pacing_preserves_callback_and_uses_recorded_offsets(self):
    clock = [1_000_000_000]
    sleeps = []
    received = []

    def sleep(seconds):
      sleeps.append(seconds)
      clock[0] += round(seconds * 1e9)

    def callback(msg, config, frame):
      received.append((msg, config, frame))
      return msg.which() == "can"

    paced = rc.pace_can_callback(callback, clock_ns=lambda: clock[0], sleep=sleep)
    messages = [SimpleNamespace(which=lambda topic=topic: topic, logMonoTime=ts)
                for topic, ts in (("carControl", 50), ("can", 100), ("can", 10_000_100),
                                  ("pandaStates", 15_000_100), ("can", 20_000_100), ("can", 35_000_100))]
    config = object()
    self.assertFalse(paced(messages[0], config, 0))
    clock[0] += 100_000_000  # pre-CAN inputs must not establish the pacing origin
    self.assertTrue(paced(messages[1], config, 1))
    self.assertEqual(sleeps, [])
    self.assertTrue(paced(messages[2], config, 2))
    self.assertFalse(paced(messages[3], config, 3))
    clock[0] += 15_000_000  # processing is now behind schedule
    self.assertTrue(paced(messages[4], config, 4))
    self.assertTrue(paced(messages[5], config, 5))
    self.assertEqual(sleeps, [0.01, 0.01])
    self.assertEqual(received, [(msg, config, frame) for frame, msg in enumerate(messages)])


class TestMatchByTime(unittest.TestCase):
  def test_exact_and_near(self):
    rec = [0, 10_000_000, 20_000_000]
    rep = [0, 14_000_000, 20_000_000]
    self.assertEqual(rc.match_by_time(rep, rec, 5_000_000), [(0, 0), (1, 1), (2, 2)])

  def test_outside_tolerance_skipped(self):
    self.assertEqual(rc.match_by_time([0, 100], [0, 10], 5), [(0, 0)])

  def test_dropped_frames(self):
    rec = [i * 10_000_000 for i in range(30)]
    kept = [i for i in range(30) if i % 3 != 2]
    rep = [rec[i] + 4_000_000 for i in kept]
    self.assertEqual(rc.match_by_time(rep, rec, 5_000_000), [(n, i) for n, i in enumerate(kept)])

  def test_tie_takes_smaller_j(self):
    self.assertEqual(rc.match_by_time([5], [0, 10], 10), [(0, 0)])

  def test_empty(self):
    self.assertEqual(rc.match_by_time([], [1, 2], 5), [])
    self.assertEqual(rc.match_by_time([1], [], 5), [])


class TestCompareSeries(unittest.TestCase):
  def test_values(self):
    rep = [(0, 1.0), (10, 2.0), (20, 5.0)]
    rec = [(0, 1.5), (10, 2.0), (20, 3.0)]
    r = rc.compare_series(rep, rec, 1)
    self.assertEqual(r["matched"], 3)
    self.assertEqual(r["total"], 3)
    self.assertAlmostEqual(r["max_abs"], 2.0)
    self.assertAlmostEqual(r["mean_abs"], (0.5 + 0.0 + 2.0) / 3)

  def test_no_match(self):
    r = rc.compare_series([(0, 1.0)], [(1000, 1.0)], 5)
    self.assertEqual(r, {"matched": 0, "total": 1, "max_abs": None, "mean_abs": None})


class TestCompareStates(unittest.TestCase):
  def test_values(self):
    rep = [(0, (True, "enabled")), (10, (False, "disabled")), (20, (True, "enabled"))]
    rec = [(0, (True, "enabled")), (10, (True, "enabled")), (1000, (True, "enabled"))]
    self.assertEqual(rc.compare_states(rep, rec, 1), {"matched": 2, "equal": 1, "total": 3})

  def test_empty(self):
    self.assertEqual(rc.compare_states([], [], 5), {"matched": 0, "equal": 0, "total": 0})

  def test_tolerance_entry(self):
    self.assertIn("selfdrived", rc.MATCH_TOL_NS)


class TestSegmentFailures(unittest.TestCase):
  def test_all_good(self):
    self.assertEqual(run(), [])

  def test_card_crash_only(self):
    procs = good_procs()
    procs[0] = rc.ProcResult("card", crash="ValueError: boom")
    self.assertEqual(run(procs, fp=None, safety=(), sendcan=0), ["card: crash ValueError: boom"])

  def test_valid_false(self):
    procs = good_procs()
    procs[1].valid = False
    self.assertEqual(run(procs), ["controlsd: check_most_messages_valid is false"])

  def test_wrong_fingerprint(self):
    self.assertEqual(run(fp="HONDA_CIVIC"), ["card: carFingerprint HONDA_CIVIC, expected HONDA_ODYSSEY_5G_MMR"])

  def test_fingerprint_none(self):
    self.assertEqual(run(fp=None), ["card: no carParams output"])

  def test_safety(self):
    self.assertEqual(len(run(safety=[("hondaBosch", 0)])), 1)
    self.assertEqual(run(safety=[("noOutput", 0), ("hondaBosch", 259)]), [])

  def test_sendcan_zero(self):
    self.assertEqual(run(sendcan=0), ["card: no sendcan frame carries messages"])

  def test_controlsd_no_output(self):
    procs = good_procs()
    procs[1].counts = {}
    self.assertEqual(run(procs), ["controlsd: no carControl output"])

  def test_plannerd_no_output(self):
    procs = good_procs()
    procs[2].counts = {"driverAssistance": 3}
    self.assertEqual(run(procs), ["plannerd: no longitudinalPlan output"])

  def test_plannerd_crash(self):
    procs = good_procs()
    procs[2] = rc.ProcResult("plannerd", crash="KeyError: x")
    self.assertEqual(run(procs), ["plannerd: crash KeyError: x"])

  def test_selfdrived_crash(self):
    procs = good_procs()
    procs[3] = rc.ProcResult("selfdrived", crash="AttributeError: x")
    self.assertEqual(run(procs), ["selfdrived: crash AttributeError: x"])

  def test_selfdrived_invalid(self):
    procs = good_procs()
    procs[3].valid = False
    self.assertEqual(run(procs), ["selfdrived: check_most_messages_valid is false"])

  def test_selfdrived_no_output(self):
    procs = good_procs()
    procs[3].counts = {"onroadEvents": 3}
    self.assertEqual(run(procs), ["selfdrived: no selfdriveState output"])

  def test_without_selfdrived(self):
    self.assertEqual(run(good_procs()[:3]), [])

  def test_custom_expectations(self):
    self.assertEqual(run(fp="OTHER", safety=[("honda", 1)], expect_fingerprint="OTHER", expect_safety=("honda", 1)), [])
    self.assertEqual(len(run(fp="OTHER", expect_fingerprint="OTHER", expect_safety=("honda", 1))), 1)


class TestNewestFirst(unittest.TestCase):
  def test_order(self):
    names = ["00000007--aa--3", "00000008--bb--2", "00000008--bb--10", "junk", "/x/00000009--cc--0"]
    self.assertEqual(rc.newest_first(names), ["/x/00000009--cc--0", "00000008--bb--10", "00000008--bb--2", "00000007--aa--3"])


class TestWiring(unittest.TestCase):
  def test_replay_segments(self):
    s = (ROOT / "tools/ody/replay_segments.py").read_text()
    for needle in ("plannerd", "from replay_checks import", "--fingerprint", "--safety-model", "--safety-param", "--pick-newest-long", "sys.exit(main("):
      self.assertIn(needle, s)
    for needle in ("len(cs) == len(rec_cs)", "rec_cc[:len(cc)]"):
      self.assertNotIn(needle, s)
    self.assertRegex(s, r'(?m)^PROCS = \(.*"selfdrived"')
    self.assertIn("compare_states", s)

  def test_prepush(self):
    s = (ROOT / "tools/ody/prepush.sh").read_text()
    self.assertIn("--pick-newest-long", s)
    self.assertNotIn("tail -40", s)
    self.assertIn("/mnt/c/Users/*/Documents/openpilot/rlogs", s)
    self.assertNotIn("head -1)/Documents", s)
    self.assertIn('FAILS+=("replay")', s)

  def test_prepush_runs_ody_tests(self):
    s = (ROOT / "tools/ody/prepush.sh").read_text()
    self.assertIn("step ody_tests python -m pytest -q -p no:cacheprovider tools/ody/tests", s)


def scan(files):
  with tempfile.TemporaryDirectory() as tmp:
    for rel, text in files.items():
      p = pathlib.Path(tmp) / rel
      p.parent.mkdir(parents=True, exist_ok=True)
      p.write_text(text, encoding="utf-8")
    r = subprocess.run([sys.executable, "-I", str(ROOT / "tools/ody/checks/importscan.py"), tmp], capture_output=True, text=True)
  return r.returncode, r.stdout.replace("\\", "/")


GOOD = {"openpilot/common/good.py": "X = 1\n", "tools/ody/ok.py": "from openpilot.common.good import X\n"}


class TestImportScan(unittest.TestCase):
  def test_tools_ody_scanned(self):
    files = dict(GOOD)
    files["openpilot/common/tests/test_skip.py"] = "from openpilot.common.missing import Y\n"
    files["tools/ody/broken.py"] = "from openpilot.common.good import Z\n"
    files["tools/ody/tests/test_gone.py"] = "import openpilot.gone\n"
    code, out = scan(files)
    self.assertEqual(code, 1)
    self.assertIn("scanned 4 files", out)
    self.assertIn("tools/ody/broken.py:  from openpilot.common.good import Z: name missing", out)
    self.assertIn("tools/ody/tests/test_gone.py:  import openpilot.gone: module missing", out)
    self.assertIn("2 problems", out)
    self.assertNotIn("openpilot.common.missing", out)

  def test_clean_tree_passes(self):
    code, out = scan(GOOD)
    self.assertEqual(code, 0)
    self.assertIn("0 problems", out)


if __name__ == "__main__":
  unittest.main()
