"""Resolve the published comparison ref for the release and cereal audits, without fetching."""

import argparse
import subprocess
import sys


def resolve(target, cwd):
  def git(*args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)

  def exists(name):
    ref = f"refs/remotes/{name}"
    # origin/HEAD is a symbolic default, rather than an explicitly named published branch.
    return (git("show-ref", "--verify", "--quiet", ref).returncode == 0
            and git("symbolic-ref", "--quiet", ref).returncode == 1)

  if target is not None:
    ref = f"origin/{target}"
    if exists(ref):
      return ref, [], None
    return "", [], f"release audit: --target {target} has no {ref} (typo? run git fetch)"

  upstream = git("rev-parse", "--symbolic-full-name", "@{u}")
  prefix = "refs/remotes/"
  full_ref = upstream.stdout.strip()
  if upstream.returncode == 0 and full_ref.startswith(prefix + "origin/"):
    ref = full_ref.removeprefix(prefix)
    if exists(ref):
      return ref, [], None

  if exists("origin/ody-next"):
    return "origin/ody-next", ["release audit: no --target and no upstream on origin, comparing with origin/ody-next"], None
  return "", ["release audit skipped: no published branch to compare with"], None


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("cwd")
  parser.add_argument("--target")
  args = parser.parse_args()
  ref, warnings, error = resolve(args.target, args.cwd)
  for warning in warnings:
    print(f"WARN {warning}", file=sys.stderr)
  if error is not None:
    print(error, file=sys.stderr)
    return 2
  if ref:
    print(ref)
  return 0


if __name__ == "__main__":
  sys.exit(main())
