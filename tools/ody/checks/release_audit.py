#!/usr/bin/env python3
"""Release audit: what changed between the published branch and this build that unit tests miss.

usage: release_audit.py <repo root> <base ref, e.g. origin/ody-test>

FAIL (exit 1):
  - a params key that exists on both sides changed type in params_keys.h. Upstream cherry-picks can do this
    (comma #39079 turned LastGPSPosition from JSON text into bytes and broke sunnypilot's map features).
    Every reader of that key is listed so they can be checked.
  - a commit in either repo (openpilot, or opendbc between the old and new pin) authored as root or with an
    empty email: the WSL git identity was not set for that repo.
  - a params key that exists on both sides lost the DONT_LOG flag (its value would start going into logs).
  - a params key that exists on both sides has DONT_LOG and gained BACKUP (its value would start going into sunnylink backups).
WARN (exit 0): params keys added or removed, other flag changes on a key, opendbc pin range not available locally.
"""
import re
import subprocess
import sys

KEY_RE = re.compile(r'\{"(\w+)",\s*\{([^}]*)\}')


def git(repo, *args):
  return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=True).stdout


def parse_params(src):
  params = {}
  for key, attrs in KEY_RE.findall(src):
    kinds = [a.strip() for a in attrs.split(",")]
    flags = frozenset(f.strip() for f in kinds[0].split("|") if f.strip())
    params[key] = (flags, kinds[1] if len(kinds) > 1 else "STRING")
  return params


def read_params(repo, ref):
  return parse_params(git(repo, "show", f"{ref}:openpilot/common/params_keys.h"))


def param_types(repo, ref):
  return {k: t for k, (_, t) in read_params(repo, ref).items()}


def fmt(flags):
  return " | ".join(sorted(flags))


def bad_authors(repo, rev_range):
  out = git(repo, "log", "--format=%h%x09%an%x09%ae%x09%s", rev_range)
  bad = []
  for line in out.splitlines():
    sha, name, email, subject = line.split("\t", 3)
    if name == "root" or not email or email.startswith("root@"):
      bad.append(f"{sha} {name} <{email}> {subject}")
  return bad


def main():
  root, base = sys.argv[1], sys.argv[2]
  fails, warns = [], []

  old_params, new_params = read_params(root, base), read_params(root, "HEAD")
  old = {k: t for k, (_, t) in old_params.items()}
  new = {k: t for k, (_, t) in new_params.items()}
  for key in sorted(old.keys() & new.keys()):
    if old[key] != new[key]:
      readers = git(root, "grep", "-n", key, "HEAD", "--", "*.py", "*.cc", "*.h").strip().splitlines()
      fails.append(f"param {key} changed type {old[key]} -> {new[key]}; check every reader:\n    " +
                   "\n    ".join(r.split(":", 1)[1] for r in readers[:20]))
  for key in sorted(old_params.keys() & new_params.keys()):
    old_flags, new_flags = old_params[key][0], new_params[key][0]
    if "DONT_LOG" in old_flags and "DONT_LOG" not in new_flags:
      fails.append(f"param {key} lost DONT_LOG ({fmt(old_flags)} -> {fmt(new_flags)}); its value would now be written to logs")
    elif {"DONT_LOG", "BACKUP"} <= new_flags and "BACKUP" not in old_flags:
      fails.append(f"param {key} gained BACKUP ({fmt(old_flags)} -> {fmt(new_flags)}); its value would now go into sunnylink backups")
    elif old_flags != new_flags:
      warns.append(f"param {key} flags changed {fmt(old_flags)} -> {fmt(new_flags)}")
  added, removed = sorted(new.keys() - old.keys()), sorted(old.keys() - new.keys())
  if added:
    warns.append(f"params added: {', '.join(added)}")
  if removed:
    warns.append(f"params removed: {', '.join(removed)}")

  for author in bad_authors(root, f"{base}..HEAD"):
    fails.append(f"openpilot commit with no real author identity: {author}")
  old_pin = git(root, "rev-parse", f"{base}:opendbc_repo").strip()
  new_pin = git(root, "rev-parse", "HEAD:opendbc_repo").strip()
  if old_pin != new_pin:
    try:
      for author in bad_authors(f"{root}/opendbc_repo", f"{old_pin}..{new_pin}"):
        fails.append(f"opendbc commit with no real author identity: {author}")
    except subprocess.CalledProcessError:
      warns.append(f"opendbc author check skipped: {old_pin[:9]}..{new_pin[:9]} not in {root}/opendbc_repo")

  for w in warns:
    print(f"WARN {w}")
  for f in fails:
    print(f"FAIL {f}")
  print(f"{len(fails)} failures, {len(warns)} warnings")
  return 1 if fails else 0


if __name__ == "__main__":
  sys.exit(main())
