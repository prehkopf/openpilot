import ast
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
failures = []

for p in ("openpilot/selfdrive/car/cruise.py", "openpilot/selfdrive/controls/controlsd.py", "tools/op.sh"):
  r = subprocess.run(["git", "show", f"ody-next:{p}"], cwd=ROOT, capture_output=True)
  if r.returncode != 0:
    failures.append(f"git show ody-next:{p} failed")
    continue
  if r.stdout.replace(b"\r\n", b"\n") != (ROOT / p).read_bytes().replace(b"\r\n", b"\n"):
    failures.append(f"{p} differs from ody-next")

test_path = ROOT / "openpilot/selfdrive/car/tests/test_cruise_speed.py"
tree = ast.parse(test_path.read_text(encoding="utf-8"))
func = None
for cls in ast.walk(tree):
  if isinstance(cls, ast.ClassDef) and cls.name == "TestVCruiseHelper":
    for n in cls.body:
      if isinstance(n, ast.FunctionDef) and n.name == "test_initialize_v_cruise":
        func = n
if func is None:
  failures.append("TestVCruiseHelper.test_initialize_v_cruise not found")
else:
  text = ast.unparse(func)
  exact = [n for n in ast.walk(func) if isinstance(n, ast.Assert) and isinstance(n.test, ast.Compare)
           and any(isinstance(o, ast.Eq) for o in n.test.ops) and "v_cruise_kph" in ast.unparse(n.test)]
  if not exact:
    failures.append("no exact == assert on v_cruise_kph")
  for s in ("round(", "V_CRUISE_INITIAL", "V_CRUISE_MAX", "for experimental_mode in (True, False)",
            "for dynamic_experimental_control in (True, False)"):
    if s not in text:
      failures.append(f"test_initialize_v_cruise lacks {s}")

for f in failures:
  print(f)
if failures:
  sys.exit(1)
print("ok")
