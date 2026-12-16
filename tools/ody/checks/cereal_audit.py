#!/usr/bin/env python3
"""Cereal audit: a schema field that changes meaning at the same ordinal makes recorded drives decode into the wrong field.

usage: cereal_audit.py <repo root> <base ref, e.g. origin/ody-test>

Compares openpilot/cereal/*.capnp at the base ref with HEAD (stdlib only, no build needed). car.capnp lives in
opendbc and is not checked.

FAIL (exit 1):
  - the same ordinal in the same struct, group, union or enum changed name or type. Scopes are fully qualified
    (nested structs, groups and named unions count separately; an anonymous union belongs to its parent).
    Allowed: a rename that only appends DEPRECATED, and a type that only gains a "Deprecated." prefix
    (upstream moves deprecated structs into deprecated.capnp without changing the wire format).
WARN (exit 0): an ordinal, a whole scope or a whole file that is gone at HEAD. Additions pass.
"""
import re
import subprocess
import sys

CEREAL_DIR = "openpilot/cereal/"
FIELD_RE = re.compile(r"^(\w+)\s*@(\d+)\s*(?::\s*(.*?))?\s*(?:=.*)?$", re.DOTALL)
STRUCT_RE = re.compile(r"^struct\s+(\w+)")
ENUM_RE = re.compile(r"^enum\s+(\w+)")
GROUP_RE = re.compile(r"^(\w+)\s*:\s*(group|union)$")


def git(repo, *args):
  return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=True).stdout


def strip_comments(text):
  return re.sub(r"#[^\n]*", "", text)


def parse_schema(text):
  """Map dotted scope path -> {ordinal: (name, type)}. Enumerants have type ''."""
  scopes = {}
  stack = []
  buf = []
  for ch in strip_comments(text):
    if ch == "{":
      head = "".join(buf).strip()
      if m := STRUCT_RE.match(head):
        stack.append(m.group(1))
      elif m := ENUM_RE.match(head):
        stack.append(m.group(1))
      elif m := GROUP_RE.match(head):
        stack.append(m.group(1))
      elif head == "union":
        stack.append(None)
      else:
        stack.append("?")
      buf = []
    elif ch == "}":
      if stack:
        stack.pop()
      buf = []
    elif ch == ";":
      if stack and (m := FIELD_RE.match("".join(buf).strip())):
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
  (old_name, old_type), (new_name, new_type) = old, new
  name_ok = new_name == old_name or new_name == old_name + "DEPRECATED"
  type_ok = new_type == old_type or new_type == "Deprecated." + old_type
  return name_ok and type_ok


def compare(old, new):
  """old/new: {file name: schema text}. Returns (fails, warns)."""
  fails, warns = [], []
  for fname in sorted(old):
    if fname not in new:
      warns.append(f"{fname} removed")
      continue
    old_scopes, new_scopes = parse_schema(old[fname]), parse_schema(new[fname])
    for scope in sorted(old_scopes):
      if scope not in new_scopes:
        warns.append(f"{fname}:{scope} removed ({len(old_scopes[scope])} ordinals)")
        continue
      for n in sorted(old_scopes[scope]):
        was = old_scopes[scope][n]
        if n not in new_scopes[scope]:
          warns.append(f"{fname}:{scope} @{n} removed (was {fmt(was)})")
        elif not same_entry(was, new_scopes[scope][n]):
          fails.append(f"{fname}:{scope} @{n} was {fmt(was)}, now {fmt(new_scopes[scope][n])}")
  return fails, warns


def load(repo, ref):
  schemas = {}
  for path in git(repo, "ls-tree", "--name-only", ref, "--", CEREAL_DIR).splitlines():
    name = path[len(CEREAL_DIR):]
    if path.startswith(CEREAL_DIR) and "/" not in name and name.endswith(".capnp"):
      schemas[name] = git(repo, "show", f"{ref}:{path}")
  return schemas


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
