"""pins_pushed.py must fail on a submodule pin that isn't on its remote and warn about branch problems."""
import itertools
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]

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


class TestPinsPushed(unittest.TestCase):
  def setUp(self):
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    self.addCleanup(tmp.cleanup)
    self.tmp = Path(tmp.name)
    self.counter = itertools.count()
    sub = self.tmp / "sub"
    sub.mkdir()
    git("init", "-q", "-b", "main", cwd=sub)
    write(sub / "a.txt", "a\n")
    git("add", "a.txt", cwd=sub)
    git("commit", "-q", "-m", "A", cwd=sub)
    self.sha_a = git("rev-parse", "HEAD", cwd=sub).stdout.strip()
    write(sub / "b.txt", "b\n")
    git("add", "b.txt", cwd=sub)
    git("commit", "-q", "-m", "B", cwd=sub)
    self.sha_b = git("rev-parse", "HEAD", cwd=sub).stdout.strip()
    self.sub = sub
    self.remote = self.tmp / "remote.git"
    self.remote.mkdir()
    git("init", "-q", "--bare", cwd=self.remote)
    git("config", "uploadpack.allowAnySHA1InWant", "true", cwd=self.remote)
    git("config", "uploadpack.allowFilter", "true", cwd=self.remote)
    git("push", "-q", str(self.remote), f"{self.sha_a}:refs/heads/main", f"{self.sha_a}:refs/heads/ody-next", cwd=sub)
    self.url = self.remote.as_uri()

  def make_super(self, pin, branch_line=None, url=None):
    root = self.tmp / f"super{next(self.counter)}"
    root.mkdir()
    git("init", "-q", "-b", "main", cwd=root)
    text = f'[submodule "opendbc"]\n\tpath = opendbc_repo\n\turl = {url or self.url}\n'
    if branch_line:
      text += f"\tbranch = {branch_line}\n"
    write(root / ".gitmodules", text)
    git("update-index", "--add", "--cacheinfo", f"160000,{pin},opendbc_repo", cwd=root)
    git("add", ".gitmodules", cwd=root)
    git("commit", "-q", "-m", "super", cwd=root)
    return root

  def run_check(self, root, *args):
    proc = subprocess.run([sys.executable, "-I", str(REPO / "tools/ody/checks/pins_pushed.py"), str(root), *args],
                          capture_output=True, text=True, timeout=300)
    return proc, f"returncode={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}"

  def test_pushed_pin_passes(self):
    proc, msg = self.run_check(self.make_super(self.sha_a))
    self.assertEqual(proc.returncode, 0, msg)
    self.assertTrue(any(line.startswith("OK") for line in proc.stdout.splitlines()), msg)
    self.assertNotIn("FAIL", proc.stdout, msg)

  def test_unpushed_pin_fails(self):
    proc, msg = self.run_check(self.make_super(self.sha_b))
    self.assertEqual(proc.returncode, 1, msg)
    for text in ("FAIL", "opendbc_repo", self.sha_b, self.url, "push ", " first"):
      self.assertIn(text, proc.stdout, msg)

  def test_unreachable_remote_warns(self):
    root = self.make_super(self.sha_a, url=(self.tmp / "missing.git").as_uri())
    proc, msg = self.run_check(root)
    self.assertEqual(proc.returncode, 0, msg)
    self.assertIn("WARN", proc.stdout, msg)
    self.assertIn("could not reach", proc.stdout, msg)

  def test_pin_not_on_target_branch_warns(self):
    git("push", "-q", str(self.remote), f"{self.sha_b}:refs/heads/other", cwd=self.sub)
    proc, msg = self.run_check(self.make_super(self.sha_b), "--target", "ody-next")
    self.assertEqual(proc.returncode, 0, msg)
    self.assertTrue(any(line.startswith("WARN") and "not on" in line and "ody-next" in line
                        for line in proc.stdout.splitlines()), msg)

  def test_pin_on_target_branch_quiet(self):
    proc, msg = self.run_check(self.make_super(self.sha_a, branch_line="ody-next"), "--target", "ody-next")
    self.assertEqual(proc.returncode, 0, msg)
    self.assertNotIn("WARN", proc.stdout, msg)

  def test_missing_target_branch_warns(self):
    proc, msg = self.run_check(self.make_super(self.sha_a), "--target", "nosuch")
    self.assertTrue(any(line.startswith("WARN") and "no branch nosuch" in line for line in proc.stdout.splitlines()), msg)

  def test_branch_line_differs_warns(self):
    proc, msg = self.run_check(self.make_super(self.sha_a, branch_line="ody-test"), "--target", "ody-next")
    self.assertTrue(any(line.startswith("WARN") and "branch=ody-test" in line for line in proc.stdout.splitlines()), msg)

  def test_prepush_wiring(self):
    lines = (REPO / "tools/ody/prepush.sh").read_text().splitlines()
    self.assertTrue(any(line.startswith("step pins_pushed") and "pins_pushed.py" in line and '--target "$TARGET"' in line
                        for line in lines), "no step pins_pushed line")
    self.assertTrue(any("pins_pushed.log" in line and "^WARN" in line for line in lines), "no WARN forwarding line")
    bash = find_bash()
    if bash is None:
      self.fail("no Git bash found")
    proc = subprocess.run([bash, "-n", "tools/ody/prepush.sh"], cwd=REPO, capture_output=True, text=True)
    self.assertEqual(proc.returncode, 0, f"returncode={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}")

  def test_readme(self):
    text = (REPO / "tools/ody/README.md").read_text()
    self.assertIn("**pins_pushed:**", text[:text.index("## Setup")])
    lessons = text[text.index("## Lessons learned"):]
    self.assertIn("pins_pushed", lessons)
    start = text.index("## Updating from upstream")
    end = text.find("\n## ", start + 1)
    self.assertIn("opendbc_repo", text[start:end if end != -1 else len(text)])


if __name__ == "__main__":
  unittest.main()
