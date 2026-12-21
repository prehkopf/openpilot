"""Synthetic published refs and comparison-step wiring, with no native prepush run."""

import os
import subprocess
import sys

import pytest

from test_opendbc_test_sh import REPO, find_bash, git

SCRIPT = REPO / "tools/ody/checks/audit_target.py"
PREPUSH = REPO / "tools/ody/prepush.sh"
FALLBACK = "WARN release audit: no --target and no upstream on origin, comparing with origin/ody-next\n"
SKIPPED = "WARN release audit skipped: no published branch to compare with\n"


@pytest.fixture
def clone(tmp_path):
  source, clone = tmp_path / "published", tmp_path / "clone"
  source.mkdir()
  git("init", "-q", "-b", "ody-next", cwd=source)
  git("commit", "--allow-empty", "-q", "-m", "published", cwd=source)
  git("branch", "ody-test", cwd=source)
  git("clone", "-q", str(source), str(clone), cwd=tmp_path)
  return clone


def resolve(cwd, *args):
  result = subprocess.run([sys.executable, "-I", str(SCRIPT), str(cwd), *args], cwd=cwd, capture_output=True, text=True, check=False)
  return result.returncode, result.stdout, result.stderr


@pytest.mark.parametrize("target", ["ody-next", "ody-test"])
def test_explicit_target(clone, target):
  assert resolve(clone, "--target", target) == (0, f"origin/{target}\n", "")


@pytest.mark.parametrize("target", ["missing", "", "ody-test~0", "ody-next^{commit}", "../ody-next", "HEAD"])
def test_bad_explicit_target_never_falls_back(clone, target):
  assert resolve(clone, f"--target={target}") == (2, "", f"release audit: --target {target} has no origin/{target} (typo? run git fetch)\n")


def test_origin_upstream(clone):
  git("switch", "-q", "-c", "work", "--track", "origin/ody-test", cwd=clone)
  assert resolve(clone) == (0, "origin/ody-test\n", "")


@pytest.mark.parametrize("detached", [False, True])
def test_without_upstream(clone, detached):
  args = ("--detach",) if detached else ("-c", "local-work")
  git("switch", "-q", *args, cwd=clone)
  assert resolve(clone) == (0, "origin/ody-next\n", FALLBACK)


def test_non_origin_upstream(clone):
  git("remote", "add", "other", str(clone.parent / "published"), cwd=clone)
  git("update-ref", "refs/remotes/other/ody-test", "HEAD", cwd=clone)
  git("switch", "-q", "-c", "work", "--track", "other/ody-test", cwd=clone)
  assert resolve(clone) == (0, "origin/ody-next\n", FALLBACK)


def test_no_remote_refs(tmp_path):
  git("init", "-q", "-b", "ody-next", cwd=tmp_path)
  assert resolve(tmp_path) == (0, "", SKIPPED)


def test_no_fetch(clone, monkeypatch, tmp_path):
  trace = tmp_path / "git-trace.log"
  monkeypatch.setenv("GIT_TRACE", str(trace))
  assert resolve(clone) == (0, "origin/ody-next\n", "")
  commands = trace.read_text(encoding="utf-8")
  assert "rev-parse" in commands and "show-ref" in commands
  assert " fetch " not in commands and " ls-remote " not in commands


def test_distinct_targets_and_syntax():
  bash = find_bash()
  assert bash, "no Git bash found"
  subprocess.run([bash, "-n", str(PREPUSH)], check=True)
  text = PREPUSH.read_text(encoding="utf-8")
  assert '--target) TARGET="$2"; AUDIT_ARGS=("--target=$2")' in text
  assert '[ -z "$TARGET" ] && TARGET=$(git rev-parse --abbrev-ref --symbolic-full-name @{u}' in text
  assert '"$CHECKS/audit_target.py" "$ROOT" "${AUDIT_ARGS[@]}"' in text
  assert 'elif [ -n "$TARGET" ]; then' in text
  assert '"$CHECKS/pins_pushed.py" "$ROOT" --target "$TARGET"' in text
  assert text.count('grep "^WARN" "$LOG/audit_target.log"') == 1
  assert 'if [ "$AUDIT_RC" -eq 0 ] && [ -n "$AUDIT_REF" ]; then' in text
  assert 'git diff --quiet "$AUDIT_REF" HEAD -- BUILD_NAME' in text
  assert 'git diff --quiet "$AUDIT_REF" HEAD -- openpilot/sunnypilot/common/version.h' in text
  assert 'version is not today\'s date ($today)' in text


@pytest.mark.parametrize("rc,ref,fail_step,expected_calls,expected_fails", [
  (2, "", "", [], ["release_audit"]),
  (0, "", "", [], []),
  (0, "origin/ody-test", "", ["release_audit", "cereal_audit"], []),
  (0, "origin/ody-next", "release_audit", ["release_audit", "cereal_audit"], ["release_audit"]),
  (0, "origin/ody-next", "cereal_audit", ["release_audit", "cereal_audit"], ["cereal_audit"]),
])
def test_comparison_steps_in_synthetic_shell(tmp_path, rc, ref, fail_step, expected_calls, expected_fails):
  bash = find_bash()
  assert bash, "no Git bash found"
  section = PREPUSH.read_text(encoding="utf-8").split("# 7. release audit", 1)[1].split("# 8. release bump", 1)[0]
  # Run only the comparison conditional with inert step/warn stubs, never the prepush script.
  conditional = section[section.index('if [ "$AUDIT_RC"'):]
  (tmp_path / "audit_target.log").write_text("test diagnostic\n", encoding="utf-8")
  stub = """
set -uo pipefail
ROOT=fixture; CHECKS=checks; LOG=.; FAILS=(); WARNS=()
step() {
  printf 'CALL %s %s\\n' "$1" "$6"
  printf 'WARN %s fixture warning\\n' "$1" > "$LOG/$1.log"
  if [ "$1" = "$FAIL_STEP" ]; then FAILS+=("$1"); fi
}
warn() { printf 'WARNING %s\\n' "$*"; WARNS+=("$*"); }
"""
  receipt = subprocess.run([bash, "-c", stub + conditional + 'printf "FAILS %s\\n" "${FAILS[*]}"'],
                           cwd=tmp_path, env=dict(os.environ, AUDIT_RC=str(rc), AUDIT_REF=ref, FAIL_STEP=fail_step),
                           capture_output=True, text=True, check=True).stdout.splitlines()
  assert [line for line in receipt if line.startswith("CALL ")] == [f"CALL {name} {ref}" for name in expected_calls]
  assert [line for line in receipt if line.startswith("WARNING ")] == [f"WARNING {name} fixture warning" for name in expected_calls]
  assert receipt[-1] == "FAILS " + " ".join(expected_fails)
