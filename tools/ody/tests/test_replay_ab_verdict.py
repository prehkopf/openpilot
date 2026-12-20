"""replay_ab_verdict.py must fail on crashes and bad logs and pass (with a review list) on value or count differences."""
import ast
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import replay_ab_verdict as rv

REPO = pathlib.Path(__file__).resolve().parents[3]
SEG = "a|b--0"
CARD_SUBS = ["sendcan", "carState", "carParams", "carOutput", "radarTracks"]
CARD_OK = dict.fromkeys(CARD_SUBS, 10)


def find_bash():
  if os.name != "nt":
    return shutil.which("bash")
  git_exe = shutil.which("git")
  if git_exe is None:
    return None
  git_path = pathlib.Path(git_exe).resolve()
  for parent in (git_path.parents[1], git_path.parents[2]):
    for rel in ("bin/bash.exe", "usr/bin/bash.exe"):
      cand = parent / rel
      if cand.exists():
        return str(cand)
  return None


def cls(new, ref, subs=CARD_SUBS, proc="card"):
  return rv.classify(SEG, proc, subs, new, ref, "new.zst", "ref.zst")


def good(counts=None):
  return rv.LogSummary(True, dict(counts or CARD_OK))


class TestClassify(unittest.TestCase):
  def assert_fails(self, v, phrase):
    self.assertTrue(v.errors)
    self.assertTrue(rv.failed([v]))
    report = rv.format_report([v])
    self.assertIn("REPLAY_AB: FAIL", report)
    self.assertIn(phrase, report)

  def test_log_name(self):
    self.assertEqual(rv.log_name("a|b--0", "card", "abc"), "a_b--0_card_abc.zst")

  def test_missing_new(self):
    self.assert_fails(cls(None, good()), "missing new log")

  def test_missing_ref(self):
    self.assert_fails(cls(good(), None), "missing reference log")

  def test_invalid(self):
    self.assert_fails(cls(rv.LogSummary(False, dict(CARD_OK)), good()), "Route did not have enough valid messages")

  def test_missing_sub(self):
    counts = {t: n for t, n in CARD_OK.items() if t != "radarTracks"}
    self.assert_fails(cls(good(counts), good()), "Expected messages")

  def test_extra_type(self):
    new = good({"lateralDelay": 5, "carState": 5})
    self.assert_fails(cls(new, good({"lateralDelay": 5}), ["lateralDelay"], "lagd"), "Expected messages")

  def test_count_diff_only(self):
    ref = good({**CARD_OK, "carState": 600})
    new = good({**CARD_OK, "carState": 598})
    v = cls(new, ref)
    self.assertEqual(v.errors, [])
    self.assertEqual(v.count_diffs, {"carState": (600, 598)})
    self.assertFalse(rv.failed([v]))
    report = rv.format_report([v])
    self.assertIn("carState: base 600, new 598", report)
    self.assertIn("REPLAY_AB: OK", report)

  def test_value_diffs(self):
    v = cls(good(), good())
    diffs = [("change", "carControl.actuators.accel", (1, 2))] * 3 + [("change", "controlsState.curvature", (1, 2))]
    rv.add_value_diffs(v, diffs)
    self.assertEqual(v.field_diffs, {"carControl.actuators.accel": 3, "controlsState.curvature": 1})
    self.assertEqual(rv.msg_type_counts(v.field_diffs), {"carControl": 3, "controlsState": 1})
    self.assertFalse(rv.failed([v]))
    report = rv.format_report([v])
    self.assertIn("carControl.actuators.accel: 3", report)
    self.assertIn("REPLAY_AB: OK", report)

  def test_note(self):
    v = cls(good(), good())
    rv.add_value_diffs(v, "msgs not aligned between logs")
    self.assertEqual(v.note, "msgs not aligned between logs")
    self.assertFalse(rv.failed([v]))
    self.assertIn("msgs not aligned between logs", rv.format_report([v]))

  def test_empty(self):
    self.assertTrue(rv.failed([]))
    self.assertIn("no process logs to check", rv.format_report([]))
    self.assertEqual(rv.format_report([]).splitlines()[-1], "REPLAY_AB: FAIL (no process logs to check)")


class TestCheckPairs(unittest.TestCase):
  def setUp(self):
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    self.addCleanup(tmp.cleanup)
    self.dir = tmp.name
    self.pairs = [("s1", "card", CARD_SUBS), ("s2", "card", CARD_SUBS)]
    for seg, commit in (("s1", "BASE"), ("s1", "NEW"), ("s2", "BASE")):
      open(os.path.join(self.dir, rv.log_name(seg, "card", commit)), "w").close()

  def run_pairs(self, load, compare):
    return rv.check_pairs(self.dir, "BASE", "NEW", self.pairs, load, compare)

  def test_missing_new(self):
    v = self.run_pairs(lambda p: (good(), []), lambda r, n, p: [])
    self.assertEqual(v[0].errors, [])
    self.assertIn("missing new log", v[1].errors[0])

  def test_load_raises(self):
    def load(p):
      raise ValueError("bad zst")
    v = self.run_pairs(load, lambda r, n, p: [])
    self.assertIn("could not read", v[0].errors[0])

  def test_compare_raises(self):
    def compare(r, n, p):
      raise AssertionError("msgs not aligned between logs")
    v = self.run_pairs(lambda p: (good(), []), compare)
    self.assertEqual(v[0].errors, [])
    self.assertEqual(v[0].note, "msgs not aligned between logs")


class TestWiring(unittest.TestCase):
  def lines(self, rel):
    return (REPO / rel).read_text().splitlines()

  def test_stdlib_only(self):
    tree = ast.parse((REPO / "tools/ody/replay_ab_verdict.py").read_text())
    for node in tree.body:
      if isinstance(node, ast.Import):
        roots = [a.name.split(".")[0] for a in node.names]
      elif isinstance(node, ast.ImportFrom):
        roots = [(node.module or "").split(".")[0]]
      else:
        continue
      for r in roots:
        self.assertIn(r, sys.stdlib_module_names)

  def test_replay_ab_sh(self):
    lines = self.lines("tools/ody/replay_ab.sh")
    self.assertTrue(any(line.startswith("set ") and "pipefail" in line for line in lines))
    last = max(i for i, line in enumerate(lines) if "test_processes.py" in line)
    self.assertLess(lines.index("rm -f diff.txt"), last)
    self.assertTrue(any("rm -f" in line and '_"$NEW".zst' in line for line in lines[:last]))
    nonempty = [line for line in lines if line.strip()]
    self.assertIn("replay_ab_verdict.py", nonempty[-1])
    self.assertNotIn("||", nonempty[-1])
    for line in lines:
      if "head -300 diff.txt" in line:
        self.assertIn("[ -f diff.txt ]", line)

  def test_prepush_step(self):
    self.assertTrue(any(line.lstrip().startswith("step replay_ab tools/ody/replay_ab.sh") for line in self.lines("tools/ody/prepush.sh")))

  def test_replay_ab_uses_each_checkouts_pythonpath(self):
    bash = find_bash()
    self.assertIsNotNone(bash)
    # Stub the expensive commands and exercise the shell wrapper with the
    # candidate PYTHONPATH inherited from prepush.
    script = r"""
root=$(cd "$1" && pwd)
candidate="$root/candidate"
reference="$root/reference"
printf 'build %s\nreplay %s\nreplay %s\nverdict %s\n' "$reference" "$reference" "$candidate" "$candidate" > "$root/expected-paths"
for checkout in "$candidate" "$reference"; do
  mkdir -p "$checkout/.venv/bin" "$checkout/openpilot/selfdrive/test/process_replay/fakedata"
  printf 'deactivate() { :; }\n' > "$checkout/.venv/bin/activate"
done
git() {
  case "$*" in
    'rev-parse --show-toplevel') echo "$candidate" ;;
    *'rev-parse FETCH_HEAD') echo BASE ;;
    *'rev-parse HEAD') echo NEW ;;
  esac
}
uv() { :; }
scons() { printf 'build %s\n' "$PYTHONPATH" >> "$root/paths"; }
python() {
  if [ "$1" = test_processes.py ]; then
    printf 'replay %s\n' "$PYTHONPATH" >> "$root/paths"
    touch "fakedata/fixture_card_$([ "$PWD" = "$reference/openpilot/selfdrive/test/process_replay" ] && echo BASE || echo NEW).zst"
  else
    printf 'verdict %s\n' "$PYTHONPATH" >> "$root/paths"
  fi
}
export PYTHONPATH="$candidate"
source tools/ody/replay_ab.sh master "$reference"
"""
    with tempfile.TemporaryDirectory() as tmp:
      proc = subprocess.run([bash, "-c", script, "bash", pathlib.Path(tmp).as_posix()],
                            cwd=REPO, capture_output=True, text=True, timeout=30)
      self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
      paths = (pathlib.Path(tmp) / "paths").read_text()
      self.assertEqual(paths, (pathlib.Path(tmp) / "expected-paths").read_text())

  def test_bash_syntax(self):
    bash = find_bash()
    if bash is None:
      self.fail("no Git bash found")
    proc = subprocess.run([bash, "-n", "tools/ody/replay_ab.sh"], cwd=REPO, capture_output=True, text=True)
    self.assertEqual(proc.returncode, 0, proc.stderr)

  def test_readme(self):
    text = (REPO / "tools/ody/README.md").read_text()
    start = text.index("## 3. A/B process replay")
    end = text.find("\n## ", start + 1)
    self.assertIn("replay_ab_verdict.py", text[start:end if end != -1 else len(text)])


if __name__ == "__main__":
  unittest.main()
