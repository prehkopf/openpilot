#!/usr/bin/env python3
# Which published ref does prepush compare with (release audit + release bump)? Prints it on stdout.
# usage: audit_target.py [--target NAME]      (run inside the repo; never fetches)
#   --target NAME  must exist as origin/NAME, else exit 2 (a typo must not silently skip the audit)
#   no --target    the branch's upstream if it is on origin, else origin/ody-next with a WARN,
#                  else nothing on stdout and a WARN that the audit is skipped
# Warnings go to stderr as lines starting with "WARN ". stdlib only (prepush runs it with python -I).
import argparse
import subprocess
import sys

FALLBACK = "ody-next"


def git(*args, cwd=None):
  return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


def origin_has(name, cwd=None):
  return bool(name) and git("rev-parse", "-q", "--verify", f"refs/remotes/origin/{name}", cwd=cwd).returncode == 0


def upstream_branch(cwd=None):
  proc = git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", cwd=cwd)
  out = proc.stdout.strip()
  if proc.returncode != 0 or not out.startswith("origin/"):
    return ""
  return out[len("origin/"):]


def resolve(target, cwd=None):
  """Returns (ref_or_empty_string, warnings_list, error_or_None)."""
  if target:
    if origin_has(target, cwd):
      return f"origin/{target}", [], None
    return "", [], f"release audit: --target {target} has no origin/{target} (typo? run git fetch)"
  upstream = upstream_branch(cwd)
  if origin_has(upstream, cwd):
    return f"origin/{upstream}", [], None
  if origin_has(FALLBACK, cwd):
    return f"origin/{FALLBACK}", [f"release audit: no --target and no upstream on origin, comparing with origin/{FALLBACK}"], None
  return "", ["release audit skipped: no published branch to compare with"], None


def main():
  ap = argparse.ArgumentParser()
  ap.add_argument("--target", default="")
  args = ap.parse_args()
  ref, warns, error = resolve(args.target)
  for w in warns:
    print(f"WARN {w}", file=sys.stderr)
  if error:
    print(error, file=sys.stderr)
    return 2
  if ref:
    print(ref)
  return 0


if __name__ == "__main__":
  sys.exit(main())
