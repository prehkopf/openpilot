"""release_audit.py: params type/flag changes, root or empty-email authors, and the opendbc pin range."""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "tools" / "ody" / "checks"))
import release_audit as ra

ENV = dict(os.environ)
ENV.update({
  "GIT_AUTHOR_NAME": "test", "GIT_COMMITTER_NAME": "test",
  "GIT_AUTHOR_EMAIL": "test@example.invalid", "GIT_COMMITTER_EMAIL": "test@example.invalid",
})

LINES = [
  '{"Foo", {PERSISTENT, BOOL}},',
  '{"Secret", {PERSISTENT | DONT_LOG, STRING}},',
  '{"ExistingBackup", {PERSISTENT | DONT_LOG | BACKUP, STRING}},',
  '{"Old", {PERSISTENT, INT, "0"}},',
  '{"Spaced", {CLEAR_ON_MANAGER_START , BOOL}},  // a  // b  // c',
]


def git(*args, cwd):
  return subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=cwd, check=True, capture_output=True, text=True, env=ENV)


def write(path, text):
  with open(path, "w", newline="\n") as f:
    f.write(text)


def header(lines):
  return "inline static std::unordered_map<std::string, ParamKeyAttributes> keys = {\n" + "".join(f"    {l}\n" for l in lines) + "};\n"


class TestReleaseAudit(unittest.TestCase):
  def setUp(self):
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    self.addCleanup(tmp.cleanup)
    self.root = Path(tmp.name) / "root"
    self.opendbc = self.root / "opendbc_repo"
    self.opendbc.mkdir(parents=True)
    git("init", "-q", "-b", "main", cwd=self.opendbc)
    write(self.opendbc / "a.txt", "a\n")
    git("add", "a.txt", cwd=self.opendbc)
    git("commit", "-q", "-m", "opendbc 1", cwd=self.opendbc)
    self.pin1 = git("rev-parse", "HEAD", cwd=self.opendbc).stdout.strip()

    git("init", "-q", "-b", "main", cwd=self.root)
    (self.root / "openpilot" / "common").mkdir(parents=True)
    write(self.root / "openpilot" / "common" / "params_keys.h", header(LINES))
    write(self.root / "openpilot" / "reader.py", 'params.get_bool("Foo")\n')
    git("add", "openpilot", cwd=self.root)
    git("update-index", "--add", "--cacheinfo", f"160000,{self.pin1},opendbc_repo", cwd=self.root)
    git("commit", "-q", "-m", "base", cwd=self.root)
    git("branch", "base", cwd=self.root)

  def run_audit(self):
    proc = subprocess.run([sys.executable, "-I", str(REPO / "tools/ody/checks/release_audit.py"), str(self.root), "base"],
                          capture_output=True, text=True, env=ENV, timeout=60)
    return proc, f"returncode={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"

  def commit_header(self, lines, author=None):
    write(self.root / "openpilot" / "common" / "params_keys.h", header(lines))
    git("add", "openpilot", cwd=self.root)
    args = ["commit", "-q", "-m", "change header"]
    if author:
      args.append(f"--author={author}")
    git(*args, cwd=self.root)

  def with_line(self, name, new_line):
    return [new_line if l.startswith(f'{{"{name}"') else l for l in LINES]

  def test_clean_passes(self):
    write(self.root / "openpilot" / "reader.py", 'params.get_bool("Foo")\nx = 1\n')
    git("add", "openpilot", cwd=self.root)
    git("commit", "-q", "-m", "reader", cwd=self.root)
    proc, msg = self.run_audit()
    self.assertEqual(proc.returncode, 0, msg)
    self.assertIn("0 failures", proc.stdout, msg)

  def test_type_change_fails_and_lists_readers(self):
    self.commit_header(self.with_line("Foo", '{"Foo", {PERSISTENT, INT}},'))
    proc, msg = self.run_audit()
    self.assertEqual(proc.returncode, 1, msg)
    self.assertIn("FAIL param Foo changed type BOOL -> INT", proc.stdout, msg)
    self.assertIn("openpilot/reader.py", proc.stdout, msg)

  def test_added_removed_warn_only(self):
    lines = [l for l in LINES if not l.startswith('{"Old"')] + ['{"New", {PERSISTENT, JSON}},']
    self.commit_header(lines)
    proc, msg = self.run_audit()
    self.assertEqual(proc.returncode, 0, msg)
    self.assertIn("WARN params added: New", proc.stdout, msg)
    self.assertIn("WARN params removed: Old", proc.stdout, msg)
    self.assertNotIn("FAIL", proc.stdout, msg)

  def test_lost_dont_log_fails(self):
    self.commit_header(self.with_line("Secret", '{"Secret", {PERSISTENT, STRING}},'))
    proc, msg = self.run_audit()
    self.assertEqual(proc.returncode, 1, msg)
    self.assertIn("FAIL param Secret lost DONT_LOG", proc.stdout, msg)
    self.assertNotIn("WARN param Secret", proc.stdout, msg)

  def test_other_flag_change_warns(self):
    self.commit_header(self.with_line("Foo", '{"Foo", {PERSISTENT | BACKUP, BOOL}},'))
    proc, msg = self.run_audit()
    self.assertEqual(proc.returncode, 0, msg)
    self.assertIn("WARN param Foo flags changed PERSISTENT -> BACKUP | PERSISTENT", proc.stdout, msg)
    lines = self.with_line("Foo", '{"Foo", {PERSISTENT | BACKUP, BOOL}},')
    self.commit_header([l.replace("CLEAR_ON_MANAGER_START ,", "CLEAR_ON_MANAGER_START | DONT_LOG,") for l in lines])
    proc, msg = self.run_audit()
    self.assertEqual(proc.returncode, 0, msg)

  def test_dont_log_gains_backup_fails(self):
    self.commit_header(self.with_line("Secret", '{"Secret", {PERSISTENT | DONT_LOG | BACKUP, STRING}},'))
    proc, msg = self.run_audit()
    self.assertEqual(proc.returncode, 1, msg)
    self.assertIn("FAIL param Secret gained BACKUP", proc.stdout, msg)
    self.assertIn("its value would now go into sunnylink backups", proc.stdout, msg)
    self.assertNotIn("FAIL param ExistingBackup", proc.stdout, msg)

  def test_new_dont_log_backup_key_warns(self):
    self.commit_header(LINES + ['{"NewSecret", {DONT_LOG | BACKUP, STRING}},'])
    proc, msg = self.run_audit()
    self.assertEqual(proc.returncode, 0, msg)
    self.assertIn("WARN params added: NewSecret", proc.stdout, msg)
    self.assertNotIn("FAIL", proc.stdout, msg)

  def test_root_author_fails(self):
    self.commit_header(self.with_line("Foo", '{"Foo", {PERSISTENT | BACKUP, BOOL}},'), author="root <root@localhost>")
    proc, msg = self.run_audit()
    self.assertEqual(proc.returncode, 1, msg)
    self.assertIn("FAIL openpilot commit with no real author identity", proc.stdout, msg)

  def test_empty_email_fails(self):
    self.commit_header(self.with_line("Foo", '{"Foo", {PERSISTENT | BACKUP, BOOL}},'), author="nobody <>")
    proc, msg = self.run_audit()
    self.assertEqual(proc.returncode, 1, msg)
    self.assertIn("FAIL openpilot commit with no real author identity", proc.stdout, msg)

  def opendbc_bad_author(self, author):
    write(self.opendbc / "a.txt", "b\n")
    git("add", "a.txt", cwd=self.opendbc)
    git("commit", "-q", "-m", "opendbc 2", f"--author={author}", cwd=self.opendbc)
    pin2 = git("rev-parse", "HEAD", cwd=self.opendbc).stdout.strip()
    git("update-index", "--add", "--cacheinfo", f"160000,{pin2},opendbc_repo", cwd=self.root)
    git("commit", "-q", "-m", "bump opendbc", cwd=self.root)
    proc, msg = self.run_audit()
    self.assertEqual(proc.returncode, 1, msg)
    self.assertIn("FAIL opendbc commit with no real author identity", proc.stdout, msg)

  def test_opendbc_root_author_fails(self):
    self.opendbc_bad_author("root <root@localhost>")

  def test_opendbc_empty_email_fails(self):
    self.opendbc_bad_author("nobody <>")

  def test_opendbc_range_missing_warns(self):
    git("update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},opendbc_repo", cwd=self.root)
    git("commit", "-q", "-m", "bump opendbc", cwd=self.root)
    proc, msg = self.run_audit()
    self.assertEqual(proc.returncode, 0, msg)
    self.assertIn("WARN opendbc author check skipped", proc.stdout, msg)

  def test_parse_params_handles_drift(self):
    params = ra.parse_params(header(LINES))
    self.assertEqual(params["Spaced"], (frozenset({"CLEAR_ON_MANAGER_START"}), "BOOL"))
    self.assertEqual(params["Old"], (frozenset({"PERSISTENT"}), "INT"))

  def test_head_params_keys(self):
    src = git("show", "HEAD:openpilot/common/params_keys.h", cwd=REPO).stdout
    expected = set(re.findall(r'^\s*\{"(\w+)",', src, re.M))
    types = ra.param_types(str(REPO), "HEAD")
    self.assertGreater(len(expected), 300)
    self.assertEqual(set(types), expected)
    self.assertEqual(types["OdysseyLoadPreset"], "INT")
    self.assertEqual(types["NavFavorites"], "JSON")
    self.assertEqual(types["LongitudinalPersonality"], "INT")
    self.assertEqual(types["LastGPSPosition"], "STRING")
    params = ra.read_params(str(REPO), "HEAD")
    self.assertIn("DONT_LOG", params["AccessToken"][0])
    self.assertIn("DONT_LOG", params["SecOCKey"][0])


if __name__ == "__main__":
  unittest.main()
