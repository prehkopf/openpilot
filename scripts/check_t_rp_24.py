"""Static checks for T-RP-24 (nav params not logged). Standard library only."""
import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
failures = []


def fail(msg):
  failures.append(msg)


def read(rel):
  return (ROOT / rel).read_text(encoding="utf-8")


def key_line(lines, key):
  found = [ln for ln in lines if f'"{key}"' in ln]
  if not found:
    fail(f"params_keys.h: no line for {key}")
    return ""
  return found[0]


def defined_functions(rel):
  return {n.name for n in ast.walk(ast.parse(read(rel))) if isinstance(n, ast.FunctionDef)}


# a, b
header = "openpilot/common/params_keys.h"
lines = read(header).splitlines()
for key, must in (("NavDestination", ["CLEAR_ON_OFFROAD_TRANSITION", "JSON"]),
                  ("MapboxToken", ["PERSISTENT", "STRING"]),
                  ("NavFavorites", ["PERSISTENT", "JSON"])):
  ln = key_line(lines, key)
  if "DONT_LOG" not in ln:
    fail(f"{header}: {key} lacks DONT_LOG")
  for m in must:
    if m not in ln:
      fail(f"{header}: {key} lost {m}")
  if "BACKUP" in ln:
    fail(f"{header}: {key} gained BACKUP")

for ln in lines:
  if ln.count("// RehkopfPilot") > 1:
    fail(f"{header}: several RehkopfPilot comments on one line: {ln.strip()[:60]}")
for key, text in (("UpdaterTargetRemote", "fork URL picked in the branch switcher"),
                  ("WhatsNewSeenBuild", "what's-new card was last shown"),
                  ("SettingsProfileApplied", "settings_profile.json version last applied")):
  if text not in key_line(lines, key):
    fail(f"{header}: {key} line lacks its comment '{text}'")

# c
m = re.search(r"class ParamKeyFlag\(IntFlag\):\n((?:[ \t]+.*\n|\n)+)", read("openpilot/common/params.py"))
if not m or not re.search(r"^\s+DONT_LOG\s*=\s*0x20\s*$", m.group(1), re.M):
  fail("params.py: ParamKeyFlag lacks DONT_LOG = 0x20")

# d
navd = ast.parse(read("openpilot/selfdrive/navigation/navd.py"))
calc = None
for node in ast.walk(navd):
  if isinstance(node, ast.ClassDef) and node.name == "RouteEngine":
    for f in node.body:
      if isinstance(f, ast.FunctionDef) and f.name == "calculate_route":
        calc = f
if calc is None:
  fail("navd.py: RouteEngine.calculate_route not found")
else:
  event_ok = False
  for n in ast.walk(calc):
    if isinstance(n, ast.Attribute) and n.attr in {"text", "content"} and isinstance(n.value, ast.Name) and n.value.id == "resp":
      fail(f"navd.py:{n.lineno}: calculate_route reads resp.{n.attr}")
    if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "event" and n.args
        and isinstance(n.args[0], ast.Constant) and n.args[0].value == "API request failed"):
      kws = {k.arg for k in n.keywords}
      event_ok = "status_code" in kws and "text" not in kws
  if not event_ok:
    fail("navd.py: 'API request failed' event missing, lacks status_code, or has text")

# e
for rel, names in (("openpilot/selfdrive/navigation/tests/test_rehkopf_nav.py",
                    ["test_nav_keys_are_dont_log", "test_rejected_request_logs_only_the_status"]),
                   ("openpilot/system/loggerd/tests/test_loggerd.py", ["test_init_data_hides_nav_params"])):
  have = defined_functions(rel)
  for name in names:
    if name not in have:
      fail(f"{rel}: missing {name}")

if failures:
  print("\n".join(failures))
  sys.exit(1)
print("ok")
