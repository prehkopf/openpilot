#!/usr/bin/env python3
"""Cereal audit: an ordinal in openpilot/cereal/*.capnp must keep its meaning between the published branch and this build.

usage: cereal_audit.py <repo root> <base ref, e.g. origin/ody-test>

Upstream merges that renumber a field make recorded drives decode into the wrong field.

FAIL (exit 1): the same ordinal in the same struct, group, union or enum changed name or type. A rename that only
  adds DEPRECATED, and a type X that became Deprecated.X (struct moved to deprecated.capnp), are the same entry.
WARN (exit 0): an ordinal, a scope (struct, group, union, enum) or a whole file was removed.
New ordinals, scopes and files are fine. car.capnp lives in opendbc and is not checked.
"""
import re
import subprocess
import sys

CEREAL_DIR = "openpilot/cereal/"
FIELD_RE = re.compile(r"^(\w+)\s*@(\d+)\s*(?::\s*(.*?))?\s*(?:=.*)?$", re.DOTALL)


def git(repo, *args):
  return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=True).stdout


def strip_comments(text):
  return re.sub(r"#[^\n]*", "", text)


def classify(buf):
  buf = buf.strip()
  for pat in (r"^struct\s+(\w+)", r"^enum\s+(\w+)", r"^(\w+)\s*:\s*(?:group|union)$"):
    m = re.match(pat, buf)
    if m:
      return m.group(1)
  if buf == "union":
    return None
  return "?"


def parse_schema(text):
  scopes = {}
  stack = []
  buf = []
  for ch in strip_comments(text):
    if ch == "{":
      stack.append(classify("".join(buf)))
      buf = []
    elif ch == "}":
      if stack:
        stack.pop()
      buf = []
    elif ch == ";":
      if stack:
        m = FIELD_RE.match("".join(buf).strip())
        if m:
          scope = ".".join(s for s in stack if s is not None)
          typ = re.sub(r"\s+", "", m.group(3) or "")
          scopes.setdefault(scope, {})[int(m.group(2))] = (m.group(1), typ)
      buf = []
    else:
      buf.append(ch)
  return scopes


def fmt(entry):
  name, typ = entry
  return name if not typ else f"{name} :{typ}"


def same_entry(old, new):
  names_ok = new[0] == old[0] or new[0] == old[0] + "DEPRECATED"
  types_ok = new[1] == old[1] or new[1] == "Deprecated." + old[1]
  return names_ok and types_ok


def compare(old, new):
  fails, warns = [], []
  for fname in sorted(old):
    if fname not in new:
      warns.append(f"{fname} removed")
      continue
    old_scopes, new_scopes = parse_schema(old[fname]), parse_schema(new[fname])
    for scope in sorted(old_scopes):
      key = f"{fname}:{scope}"
      if scope not in new_scopes:
        warns.append(f"{key} removed ({len(old_scopes[scope])} ordinals)")
        continue
      for n in sorted(old_scopes[scope]):
        o = old_scopes[scope][n]
        if n not in new_scopes[scope]:
          warns.append(f"{key} @{n} removed (was {fmt(o)})")
        elif not same_entry(o, new_scopes[scope][n]):
          fails.append(f"{key} @{n} was {fmt(o)}, now {fmt(new_scopes[scope][n])}")
  return fails, warns


def load(repo, ref):
  out = git(repo, "ls-tree", "--name-only", ref, "--", CEREAL_DIR)
  files = {}
  for path in out.splitlines():
    path = path.strip()
    if path.endswith(".capnp") and path.startswith(CEREAL_DIR) and "/" not in path[len(CEREAL_DIR):]:
      files[path[len(CEREAL_DIR):]] = git(repo, "show", f"{ref}:{path}")
  return files


def main():
  root, base = sys.argv[1], sys.argv[2]
  fails, warns = compare(load(root, base), load(root, "HEAD"))
  for w in warns:
    print(f"WARN {w}")
  for f in fails:
    print(f"FAIL {f}")
  print(f"{len(fails)} failures, {len(warns)} warnings")
  return 1 if fails else 0


if __name__ == "__main__":
  sys.exit(main())
