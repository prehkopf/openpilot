"""audit_target.py decides which published ref the release audit and release bump use; prepush must use it."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "tools/ody/checks/audit_target.py"

ENV = dict(os.environ)
ENV.update({
  "GIT_AUTHOR_NAME": "test", "GIT_COMMITTER_NAME": "test",
  "GIT_AUTHOR_EMAIL": "test@example.invalid", "GIT_COMMITTER_EMAIL": "test@example.invalid",
})


def find_bash():
  if os.name != "nt":
    return shutil.which("bash")
  git_exe = shutil.which("git")
  if git_exe is None:
    return None
  git_path = Path(git_exe).resolve()
  for parent in (git_path.parents[1], git_path.parents[2]):
    for rel in ("bin/bash.exe", "usr/bin/bash.exe"):
      cand = parent / rel
      if cand.exists():
        return str(cand)
  return None


def git(*args, cwd):
  return subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=cwd, check=True, capture_output=True, text=True, env=ENV)


def write(path, text):
  with open(path, "w", newline="\n") as f:
    f.write(text)


class TestAuditTarget(unittest.TestCase):
  def setUp(self):
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    self.addCleanup(tmp.cleanup)
    self.root = Path(tmp.name)
    self.pub = self.root / "pub"
    self.clone = self.root / "clone"
    self.pub.mkdir()
    git("init", "-q", "-b", "ody-next", cwd=self.pub)
    write(self.pub / "a.txt", "a\n")
    git("add", "a.txt", cwd=self.pub)
    git("commit", "-q", "-m", "one", cwd=self.pub)
    git("branch", "ody-test", cwd=self.pub)
    git("clone", "-q", str(self.pub), str(self.clone), cwd=self.root)

  def run_script(self, *args, cwd=None):
    return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], cwd=cwd or self.clone, capture_output=True, text=True, env=ENV)

  def test_upstream_used(self):
    git("checkout", "-q", "-b", "feat", "--track", "origin/ody-test", cwd=self.clone)
    proc = self.run_script()
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.strip(), "origin/ody-test")
    self.assertNotIn("WARN", proc.stderr)

  def test_no_upstream_falls_back(self):
    git("checkout", "-q", "-b", "local", "--no-track", "origin/ody-test", cwd=self.clone)
    detached = False
    for _ in range(2):
      proc = self.run_script()
      self.assertEqual(proc.returncode, 0, proc.stderr)
      self.assertEqual(proc.stdout.strip(), "origin/ody-next", f"detached={detached}")
      self.assertIn("WARN", proc.stderr)
      self.assertIn("origin/ody-next", proc.stderr)
      git("checkout", "-q", "--detach", cwd=self.clone)
      detached = True

  def test_explicit_target_ok(self):
    proc = self.run_script("--target", "ody-test")
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout.strip(), "origin/ody-test")
    self.assertNotIn("WARN", proc.stderr)

  def test_bad_target_fails(self):
    proc = self.run_script("--target", "ody-nxt")
    self.assertNotEqual(proc.returncode, 0)
    self.assertEqual(proc.stdout, "")
    self.assertIn("origin/ody-nxt", proc.stderr)

  def test_bad_target_does_not_fall_back_even_with_upstream(self):
    git("checkout", "-q", "-b", "feat", "--track", "origin/ody-test", cwd=self.clone)
    proc = self.run_script("--target", "ody-nxt")
    self.assertNotEqual(proc.returncode, 0)
    self.assertEqual(proc.stdout, "")

  def test_no_origin_refs_skips(self):
    lone = self.root / "lone"
    lone.mkdir()
    git("init", "-q", "-b", "main", cwd=lone)
    write(lone / "a.txt", "a\n")
    git("add", "a.txt", cwd=lone)
    git("commit", "-q", "-m", "one", cwd=lone)
    proc = self.run_script(cwd=lone)
    self.assertEqual(proc.returncode, 0, proc.stderr)
    self.assertEqual(proc.stdout, "")
    self.assertIn("release audit skipped: no published branch to compare with", proc.stderr)
    self.assertIn("WARN", proc.stderr)

  def test_prepush_wiring(self):
    text = (REPO / "tools/ody/prepush.sh").read_text()
    self.assertIn("audit_target.py", text)
    self.assertIn('FAILS+=("release_audit")', text)
    self.assertNotIn("@{u}", text)
    self.assertNotIn("origin/$TARGET", text)
    bump = [line for line in text.splitlines() if "BUILD_NAME" in line and "git diff" in line]
    self.assertTrue(bump, "no BUILD_NAME diff line")
    for line in bump:
      self.assertIn("$AUDIT_REF", line)
    bash = find_bash()
    if bash is None:
      self.skipTest("no bash found")
    proc = subprocess.run([bash, "-n", "tools/ody/prepush.sh"], cwd=REPO, capture_output=True, text=True)
    self.assertEqual(proc.returncode, 0, f"returncode={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}")


if __name__ == "__main__":
  unittest.main()
