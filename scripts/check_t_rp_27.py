import ast
import pathlib
import sys

TEST = pathlib.Path("openpilot/selfdrive/controls/tests/test_launch_boost_report.py")
REPORT = pathlib.Path("tools/ody/drive_report/stop_launch_report.py")
EVAL = pathlib.Path("tools/ody/drive_report/launch_eval.py")
METRICS = pathlib.Path("tools/ody/drive_report/launch_metrics.py")
TESTS = [
  "test_report_ask_matches_green_light_launch",
  "test_report_keeps_one_launch_across_frames",
  "test_report_has_no_launch_constants",
]
ALLOWED = {"numpy", "math", "statistics", "__future__", "typing"}


def parse(path, fails):
  try:
    src = path.read_text(encoding="utf-8")
    return src, ast.parse(src)
  except (OSError, SyntaxError) as e:
    fails.append(f"{path}: cannot read/parse: {e}")
    return None, None


def main():
  fails = []

  _, tree = parse(TEST, fails)
  if tree is not None:
    funcs = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    for name in TESTS:
      if name not in funcs:
        fails.append(f"{TEST}: missing {name}")

  src, tree = parse(REPORT, fails)
  if tree is not None:
    for n in tree.body:
      if isinstance(n, ast.Import) and any(a.name.startswith("openpilot.tools.lib.logreader") for a in n.names):
        fails.append(f"{REPORT}: module-level import of logreader")
      if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("openpilot.tools.lib.logreader"):
        fails.append(f"{REPORT}: module-level import of logreader")
    if "== 33" in src:
      fails.append(f"{REPORT}: hardcoded 33-point filter still present")
    if "NO_MODEL_ASK" in src:
      fails.append(f"{REPORT}: NO_MODEL_ASK still present")
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "green_light_accel"), None)
    if fn is None or not fn.args.args or fn.args.args[0].arg != "frames":
      fails.append(f"{REPORT}: green_light_accel missing or first argument is not 'frames'")

  src, tree = parse(EVAL, fails)
  if tree is not None:
    if not any(isinstance(n, ast.ImportFrom) and n.module == "launch_metrics" for n in ast.walk(tree)):
      fails.append(f"{EVAL}: no import from launch_metrics")
    if "LAUNCH_DISARM_SPEED" not in src:
      fails.append(f"{EVAL}: LAUNCH_DISARM_SPEED not used")

  _, tree = parse(METRICS, fails)
  if tree is not None:
    for n in tree.body:
      mods = []
      if isinstance(n, ast.Import):
        mods = [a.name.split(".")[0] for a in n.names]
      elif isinstance(n, ast.ImportFrom):
        mods = [(n.module or "").split(".")[0]]
      for m in mods:
        if m not in ALLOWED:
          fails.append(f"{METRICS}: import of {m} not allowed")
    funcs = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    for name in ("launch_response", "summarize"):
      if name not in funcs:
        fails.append(f"{METRICS}: missing {name}")

  for f in fails:
    print(f)
  if fails:
    return 1
  print("ok")
  return 0


if __name__ == "__main__":
  sys.exit(main())
