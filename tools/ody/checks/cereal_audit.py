#!/usr/bin/env python3
"""Cereal audit: a schema field that changes meaning at the same ordinal makes recorded drives decode into the wrong field.

usage: cereal_audit.py <repo root> <base ref, e.g. origin/ody-test>

Compares openpilot/cereal/*.capnp at the base ref with HEAD (stdlib only, no build needed). car.capnp lives in
opendbc and is not checked.

FAIL (exit 1):
  - the same ordinal in the same struct, group, union or enum changed name or type. Scopes are fully qualified
    (nested structs, groups and named unions count separately; an anonymous union belongs to its parent).
    Allowed: a rename that only appends DEPRECATED, a type that only gains a "Deprecated." prefix (upstream moves
    deprecated structs into deprecated.capnp without changing the wire format), and a type spelled with or
    without its scope qualifier (`:Car.CarState` vs `:CarState`).
  - group and named-union members share ordinals with their parent struct, so an ordinal that moves into or out
    of a group (or between groups) is compared across the move: same name and type is fine, anything else fails.
INFO (exit 0): a reserved slot was claimed. An old field whose name contains "reserved" (customReserved10,
  xRESERVED1) is a placeholder that nothing recorded ever used, so it may become any real field. This is how
  sunnypilot adds services. Not allowed: a renamed or retyped field whose old name is not a placeholder.
WARN (exit 0): an ordinal, a whole scope or a whole file that is gone at HEAD. Additions pass.

Known limits: a struct renamed at the same ordinal (`:OldName` to `:NewName`) is wire-compatible in the type but
still fails (the field is then read under a new meaning; review it by hand). Comparison is by schema text only.
"""
import re
import subprocess
import sys

CEREAL_DIR = "openpilot/cereal/"
FIELD_RE = re.compile(r"^(\w+)\s*@(\d+)\s*(?::\s*(.*?))?\s*(?:=.*)?$", re.DOTALL)
STRUCT_RE = re.compile(r"^struct\s+(\w+)")
ENUM_RE = re.compile(r"^enum\s+(\w+)")
GROUP_RE = re.compile(r"^(\w+)\s*:\s*(group|union)$")
COMMENT_OR_STRING_RE = re.compile(r'"(?:\\.|[^"\\\n])*"|#[^\n]*')
PRIMITIVES = {"Void", "Bool", "Int8", "Int16", "Int32", "Int64", "UInt8", "UInt16", "UInt32", "UInt64",
              "Float32", "Float64", "Text", "Data", "AnyPointer", "AnyStruct", "AnyList", "Capability"}


def git(repo, *args):
  return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, check=True).stdout


def strip_comments(text):
  """Drop '#' comments. String literals are kept out of the parse (a '#', brace or ';' inside one is not syntax)."""
  return COMMENT_OR_STRING_RE.sub(lambda m: '""' if m.group(0).startswith('"') else "", text)


def parse_scopes(text):
  """Returns (scopes, kinds). scopes: dotted scope path -> {ordinal: (name, type)}, enumerants have type ''.
  kinds: scope path -> 'struct' | 'enum' | 'group' | 'other' (a named union counts as a group)."""
  scopes = {}
  kinds = {}
  stack = []
  buf = []
  for ch in strip_comments(text):
    if ch == "{":
      head = "".join(buf).strip()
      kind = None
      if m := STRUCT_RE.match(head):
        stack.append(m.group(1))
        kind = "struct"
      elif m := ENUM_RE.match(head):
        stack.append(m.group(1))
        kind = "enum"
      elif m := GROUP_RE.match(head):
        stack.append(m.group(1))
        kind = "group"
      elif head == "union":
        stack.append(None)
      else:
        stack.append("?")
        kind = "other"
      if kind:
        kinds[".".join(s for s in stack if s is not None)] = kind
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
  return scopes, kinds


def parse_schema(text):
  """Map dotted scope path -> {ordinal: (name, type)}. Enumerants have type ''."""
  return parse_scopes(text)[0]


def flatten(scopes, kinds):
  """{struct path: {ordinal: (scope path, (name, type))}}. Group and named-union members share their parent
  struct's ordinal space, so they are listed under the struct that owns them. Enums stay out."""
  flat = {}
  for scope, entries in scopes.items():
    if kinds.get(scope) == "enum":
      continue
    root = scope
    while kinds.get(root) == "group" and "." in root:
      root = root.rpartition(".")[0]
    for n, entry in entries.items():
      flat.setdefault(root, {})[n] = (scope, entry)
  return flat


def fmt(entry):
  name, typ = entry
  return name if not typ else f"{name} :{typ}"


def _name_equal(a, b):
  """Two spellings of one type name: same last component and the shorter qualifier is a suffix of the longer."""
  if a == b:
    return True
  pa, pb = a.split("."), b.split(".")
  if pa[-1] != pb[-1]:
    return False
  short, long_ = sorted((pa, pb), key=len)
  return long_[len(long_) - len(short):] == short


def type_equal(a, b):
  """Equal after ignoring scope qualifiers (`Car.CarState` == `CarState`, `List(Car.X)` == `List(X)`). A different
  type name never compares equal."""
  if a == b:
    return True
  ta, tb = re.split(r"([\w.]+)", a), re.split(r"([\w.]+)", b)
  if len(ta) != len(tb):
    return False
  for x, y in zip(ta, tb, strict=True):
    if x == y:
      continue
    if not (re.fullmatch(r"[\w.]+", x) and re.fullmatch(r"[\w.]+", y) and _name_equal(x, y)):
      return False
  return True


def same_entry(old, new):
  (old_name, old_type), (new_name, new_type) = old, new
  name_ok = new_name == old_name or new_name == old_name + "DEPRECATED"
  return name_ok and type_equal(new_type, old_type)


def is_reserved_slot(old):
  """An old field that is only a placeholder: its name says reserved, and a struct type (if any) is a Reserved
  placeholder too. A reserved-named field of some real struct is not free to change."""
  name, typ = old
  if "reserved" not in name.lower():
    return False
  last = typ.split(".")[-1]
  is_struct_ref = bool(typ) and not typ.startswith("List(") and last not in PRIMITIVES and last[:1].isupper()
  return not is_struct_ref or "reserved" in last.lower()


def check(old, new, where, fails, infos, note=""):
  """Compare one ordinal's old entry with its new one; where = text for the report."""
  if same_entry(old, new):
    return
  if is_reserved_slot(old):
    infos.append(f"{where} claimed reserved slot (was {fmt(old)}, now {fmt(new)}){note}")
  else:
    fails.append(f"{where} was {fmt(old)}, now {fmt(new)}{note}")


def compare_full(old, new):
  """old/new: {file name: schema text}. Returns (fails, warns, infos)."""
  fails, warns, infos = [], [], []
  for fname in sorted(old):
    if fname not in new:
      warns.append(f"{fname} removed")
      continue
    (old_scopes, old_kinds), (new_scopes, new_kinds) = parse_scopes(old[fname]), parse_scopes(new[fname])
    old_flat, new_flat = flatten(old_scopes, old_kinds), flatten(new_scopes, new_kinds)
    # ordinals that moved between a struct and its groups: judged here, not as a removal below
    moved = set()
    for root in sorted(old_flat):
      for n in sorted(old_flat[root]):
        was_scope, was = old_flat[root][n]
        now = new_flat.get(root, {}).get(n)
        if now and now[0] != was_scope:
          moved.add((was_scope, n))
          check(was, now[1], f"{fname}:{was_scope} @{n}", fails, infos, f" (moved to {now[0]})")
    for scope in sorted(old_scopes):
      if scope not in new_scopes:
        left = [n for n in old_scopes[scope] if (scope, n) not in moved]
        if left:
          warns.append(f"{fname}:{scope} removed ({len(left)} ordinals)")
        continue
      for n in sorted(old_scopes[scope]):
        was = old_scopes[scope][n]
        if (scope, n) in moved:
          continue
        if n not in new_scopes[scope]:
          warns.append(f"{fname}:{scope} @{n} removed (was {fmt(was)})")
        else:
          check(was, new_scopes[scope][n], f"{fname}:{scope} @{n}", fails, infos)
  return fails, warns, infos


def compare(old, new):
  """old/new: {file name: schema text}. Returns (fails, warns)."""
  fails, warns, _ = compare_full(old, new)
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
  fails, warns, infos = compare_full(load(root, base), load(root, "HEAD"))
  for i in infos:
    print(f"INFO {i}")
  for w in warns:
    print(f"WARN {w}")
  for f in fails:
    print(f"FAIL {f}")
  print(f"{len(fails)} failures, {len(warns)} warnings" + (f", {len(infos)} claimed reserved slots" if infos else ""))
  return 1 if fails else 0


if __name__ == "__main__":
  sys.exit(main())
