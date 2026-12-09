import ast
import pathlib
import sys

TEST = pathlib.Path("openpilot/selfdrive/locationd/test/test_mount_tolerance.py")
TESTS = [
  "test_calibrationd_limits_pinned",
  "test_locationd_input_invalid_pinned",
  "test_pitch_spread_past_comma_stays_calibrated",
  "test_pitch_spread_36deg_stays_calibrated",
  "test_pitch_spread_past_40deg_recalibrates",
  "test_yaw_spread_cannot_trigger_reset",
]
CAL_MOD = "openpilot.selfdrive.locationd.calibrationd"
CAL_NAMES = ["MAX_ALLOWED_YAW_SPREAD", "MAX_ALLOWED_PITCH_SPREAD", "PITCH_LIMITS", "YAW_LIMITS", "sanity_clip", "Calibrator"]
LOC_MOD = "openpilot.selfdrive.locationd.locationd"
LOC_NAMES = ["INPUT_INVALID_LIMIT", "INPUT_INVALID_RECOVERY"]


def imports_name(tree, module, name):
  return any(isinstance(n, ast.ImportFrom) and n.module == module and any(a.name == name for a in n.names) for n in ast.walk(tree))


def main():
  fails = []
  try:
    src = TEST.read_text(encoding="utf-8")
    tree = ast.parse(src)
  except (OSError, SyntaxError) as e:
    print(f"{TEST}: cannot read/parse: {e}")
    return 1

  funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
  for name in TESTS:
    if name not in funcs:
      fails.append(f"{TEST}: missing {name}")
  if not any(isinstance(n, ast.FunctionDef) and n.name == "feed" for n in tree.body):
    fails.append(f"{TEST}: module-level feed missing")
  for name in CAL_NAMES:
    if not imports_name(tree, CAL_MOD, name):
      fails.append(f"{TEST}: {name} not imported from {CAL_MOD}")
  for name in LOC_NAMES:
    if not imports_name(tree, LOC_MOD, name):
      fails.append(f"{TEST}: {name} not imported from {LOC_MOD}")
  for s in ("np.radians(20)", "np.radians(40)"):
    if s not in src:
      fails.append(f"{TEST}: {s} not found")
  yaw = funcs.get("test_yaw_spread_cannot_trigger_reset")
  if yaw is not None and ast.get_docstring(yaw) is None:
    fails.append(f"{TEST}: test_yaw_spread_cannot_trigger_reset has no docstring")
  for n in ast.walk(tree):
    if isinstance(n, ast.ImportFrom) and n.module and "test_calibrationd" in n.module:
      fails.append(f"{TEST}: imports from test_calibrationd")
    if isinstance(n, ast.Import) and any("test_calibrationd" in a.name for a in n.names):
      fails.append(f"{TEST}: imports test_calibrationd")

  for f in fails:
    print(f)
  if fails:
    return 1
  print("ok")
  return 0


if __name__ == "__main__":
  sys.exit(main())
