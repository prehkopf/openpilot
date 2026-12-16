import ast
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import replay_checks as rc
from test_opendbc_test_sh import find_bash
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
    procs[3].counts = {"onroadEvents": 10}
    self.assertEqual(run(procs), ["selfdrived: no selfdriveState output"])

  def test_selfdrived_missing_from_run_is_not_a_failure(self):
    self.assertEqual(run(good_procs()[:3]), [])

  def test_custom_expectations(self):
    self.assertEqual(run(fp="OTHER", safety=[("honda", 1)], expect_fingerprint="OTHER", expect_safety=("honda", 1)), [])
    self.assertEqual(len(run(fp="OTHER", expect_fingerprint="OTHER", expect_safety=("honda", 1))), 1)


class TestCompareStates(unittest.TestCase):
  def test_counts_equal_values_among_matched(self):
    rec = [(0, (False, "disabled")), (10, (True, "enabled")), (20, (True, "enabled"))]
    rep = [(0, (False, "disabled")), (11, (True, "enabled")), (21, (True, "softDisabling")), (500, (True, "enabled"))]
    r = rc.compare_states(rep, rec, 2)
    self.assertEqual(r, {"matched": 3, "total": 4, "same": 2})
    self.assertEqual(rc.fmt_states(r), "same 2/3 matched (replayed 4)")

  def test_no_match(self):
    self.assertEqual(rc.compare_states([(0, 1)], [(1000, 1)], 5), {"matched": 0, "total": 1, "same": 0})

  def test_tolerance_entry(self):
    self.assertEqual(rc.MATCH_TOL_NS["selfdrived"], 5_000_000)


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

  def test_replay_segments_runs_selfdrived(self):
    tree = ast.parse((ROOT / "tools/ody/replay_segments.py").read_text())
    procs = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign) and n.targets[0].id == "PROCS")
    self.assertIn("selfdrived", procs)
    for p in procs:
      self.assertIn(p, rc.MATCH_TOL_NS)

  def test_prepush(self):
    s = (ROOT / "tools/ody/prepush.sh").read_text()
    self.assertIn("--pick-newest-long", s)
    self.assertNotIn("tail -40", s)
    self.assertNotIn("grep -v -E", s)  # the old "first folder under /mnt/c/Users" guess

  def test_prepush_runs_ody_tests(self):
    s = (ROOT / "tools/ody/prepush.sh").read_text()
    self.assertIn("step ody_tests python -m pytest -q -p no:cacheprovider tools/ody/tests", s)


PREPUSH = (ROOT / "tools/ody/prepush.sh").read_text()


def prepush_bash(snippet, *args):
  """Run a snippet cut out of prepush.sh (the script itself needs a build) under bash; returns (exit code, stdout)."""
  bash = find_bash()
  if bash is None:
    raise AssertionError("no bash found")
  r = subprocess.run([bash, "-c", snippet, "bash", *args], capture_output=True, text=True)
  return r.returncode, r.stdout


def cut(pattern):
  m = re.search(pattern, PREPUSH, re.M | re.S)
  if m is None:
    raise AssertionError(f"prepush.sh has nothing matching {pattern!r}")
  return m.group(0)


class TestPrepushRlogs(unittest.TestCase):
  def setUp(self):
    self.FUNC = cut(r"^default_rlogs\(\) \{.*?^\}")

  def default_rlogs(self, *users):
    """Make <users dir>/<each given path>, run default_rlogs on it, return its output relative to the users dir."""
    with tempfile.TemporaryDirectory() as tmp:
      base = pathlib.Path(tmp).as_posix()
      for u in users:
        (pathlib.Path(tmp) / u).mkdir(parents=True)
      return prepush_bash(self.FUNC + '\ndefault_rlogs "$1"', base)[1].strip().removeprefix(base).lstrip("/")

  def test_first_user_with_an_rlogs_folder(self):
    # the old guess took the first folder under Users ("Alice" here), whether or not it holds rlogs
    self.assertEqual(self.default_rlogs("Alice/Documents", "Public/Documents", "Patrick/Documents/openpilot/rlogs", "Zed/Documents/openpilot/rlogs"),
                     "Patrick/Documents/openpilot/rlogs")

  def test_none_exists(self):
    self.assertEqual(self.default_rlogs("Default/Documents", "Public"), "")

  def test_no_users_dir(self):
    self.assertEqual(prepush_bash(self.FUNC + '\ndefault_rlogs "$1"', "/nonexistent-dir-for-test")[1].strip(), "")


class TestPrepushMissingSegment(unittest.TestCase):
  # step 5 of prepush.sh with stubs: python finds no segment
  STUBS = 'python() { return 0; }\nstep() { echo "STEP $*"; }\nwarn() { echo "WARN $*"; WARNS+=("$*"); }\nFAILS=(); WARNS=(); RLOGS=/nonexistent\n'

  def run_block(self, target, explicit=False):
    """target / explicit as the option parser leaves them (explicit: --target was given)."""
    block = cut(r"^SEG=\$\(.*?^else warn .*?; fi$")
    func = cut(r"^release_line\(\) \{.*?^\}") if "release_line()" in PREPUSH else ""  # absent: judge the block's behaviour alone
    return prepush_bash(f'{self.STUBS}{func}\nTARGET="$1"; TARGET_EXPLICIT="$2"\n{block}\necho "FAILS=${{FAILS[*]}} WARNS=${{#WARNS[@]}}"',
                        target, "1" if explicit else "0")[1]

  def assert_fails(self, out, target):
    self.assertIn("FAIL  replay", out)
    self.assertIn(target, out)
    self.assertIn("FAILS=replay WARNS=0", out)

  def assert_warns(self, out):
    self.assertIn("WARN no segment with openpilot long", out)
    self.assertIn("FAILS= WARNS=1", out)

  def test_release_line_upstream_fails(self):
    for line in ("ody-dev", "ody-qa", "ody-test", "ody-next"):
      self.assert_fails(self.run_block(line), line)

  def test_explicit_target_fails(self):
    self.assert_fails(self.run_block("some-other-branch", explicit=True), "some-other-branch")

  def test_work_branch_upstream_only_warns(self):
    # RP-60 resolves TARGET to a work branch's own upstream (origin/t/... -> t/...): not a push to a release line
    self.assert_warns(self.run_block("t/RP-30-swarm"))

  def test_no_target_only_warns(self):
    self.assert_warns(self.run_block(""))

  def test_empty_explicit_target_only_warns(self):
    self.assert_warns(self.run_block("", explicit=True))

  def test_release_line_names_are_exact(self):
    func = cut(r"^release_line\(\) \{.*?^\}")
    for name, want in (("ody-next", 0), ("ody-next-old", 1), ("t/ody-next", 1), ("main", 1), ("", 1)):
      self.assertEqual(prepush_bash(func + '\nrelease_line "$1"', name)[0], want, name)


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
