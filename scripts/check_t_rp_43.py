import ast
import pathlib
import sys

REPORT = pathlib.Path("tools/ody/drive_report/turn_intent_report.py")
TEST = pathlib.Path("tools/ody/tests/test_turn_intent_report.py")
README = pathlib.Path("tools/ody/README.md")
FUNCS = ["carstate_of", "read_seg", "starts", "simulate_route", "braked_before", "heading_deg", "merge_starts", "classify", "summarize",
         "format_report", "main"]
GLOBALS = ["HEADING_S", "TURN_DEG", "MATCH_S", "LC_PARAMS"]
TESTS = ["test_turn_starts_only_without_window", "test_highway_lane_change_starts_in_both", "test_braked_and_heading",
         "test_classify_and_summarize", "test_format_report", "test_docs"]
NEEDLES = ["TURN_INTENT_BRAKE_WINDOW", "angularVelocityDevice", "initData", "desireState"]


def parse(path, fails):
  try:
    src = path.read_text(encoding="utf-8")
    return src, ast.parse(src)
  except (OSError, SyntaxError) as e:
    fails.append(f"{path}: cannot read/parse: {e}")
    return None, None


def main():
  fails = []
  src, tree = parse(REPORT, fails)
  if tree is not None:
    funcs = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    for name in FUNCS:
      if name not in funcs:
        fails.append(f"{REPORT}: missing function {name}")
    assigned = set()
    for n in tree.body:
      if isinstance(n, ast.Assign):
        assigned |= {t.id for t in n.targets if isinstance(t, ast.Name)}
      if isinstance(n, ast.Import) and any(a.name.startswith("openpilot") for a in n.names):
        fails.append(f"{REPORT}: module-level import of openpilot")
      if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("openpilot"):
        fails.append(f"{REPORT}: module-level import from {n.module}")
    for name in GLOBALS:
      if name not in assigned:
        fails.append(f"{REPORT}: module-level {name} not assigned")
    if not any(isinstance(n, ast.ImportFrom) and n.module == "openpilot.common.prefix" and any(a.name == "OpenpilotPrefix" for a in n.names)
               for n in ast.walk(tree)):
      fails.append(f"{REPORT}: OpenpilotPrefix not imported from openpilot.common.prefix")
    for s in NEEDLES:
      if s not in src:
        fails.append(f"{REPORT}: {s} not found")

  _, tree = parse(TEST, fails)
  if tree is not None:
    funcs = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    for name in TESTS:
      if name not in funcs:
        fails.append(f"{TEST}: missing {name}")

  try:
    if "drive_report/turn_intent_report.py" not in README.read_text(encoding="utf-8"):
      fails.append(f"{README}: turn_intent_report.py not mentioned")
  except OSError as e:
    fails.append(f"{README}: {e}")

  for f in fails:
    print(f)
  if fails:
    sys.exit(1)
  print("ok")


if __name__ == "__main__":
  main()
