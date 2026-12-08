"""
Pins brikowski/openpilot fixes listed in README Credits, so an upstream merge that reverts one fails here:
engage speed (no Experimental jump), controlsd longControlState ordering, and op_switch low-memory git flags.
Stdlib only: reads the sources, imports nothing from openpilot.
"""
import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
CONTROLSD = REPO / "openpilot/selfdrive/controls/controlsd.py"
CRUISE = REPO / "openpilot/selfdrive/car/cruise.py"
OP_SH = REPO / "tools/op.sh"


def read(path):
  return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def long_control_state_problems(src):
  tree = ast.parse(src)
  calls = []
  assigns = []
  for node in ast.walk(tree):
    if isinstance(node, ast.Call):
      f = node.func
      if (isinstance(f, ast.Attribute) and f.attr == "update" and isinstance(f.value, ast.Attribute) and f.value.attr == "LoC"
          and isinstance(f.value.value, ast.Name) and f.value.value.id == "self"):
        calls.append(node)
    elif isinstance(node, ast.Assign):
      for t in node.targets:
        if isinstance(t, ast.Attribute) and t.attr == "longControlState" and ast.unparse(t.value).split(".")[-1] == "actuators":
          assigns.append(node)
  problems = []
  if len(calls) != 1:
    problems.append(f"expected exactly one self.LoC.update call, found {len(calls)}")
  if len(assigns) != 1:
    problems.append(f"expected exactly one actuators.longControlState assignment, found {len(assigns)}")
  if len(calls) == 1 and len(assigns) == 1 and assigns[0].lineno <= calls[0].end_lineno:
    problems.append("actuators.longControlState is assigned before self.LoC.update finishes")
  return problems


def op_switch_problems(src):
  m = re.search(r"^function op_switch\(\) \{\n(.*?)^\}", src, re.M | re.S)
  if m is None:
    return ["op_switch() not found"]
  body = re.sub(r"\\\n", " ", m.group(1))
  lines = [" ".join(line.split()) for line in body.split("\n")]
  lines = [line for line in lines if line.startswith("git ")]
  fetches = [line for line in lines if " fetch " in f" {line} "]
  updates = [line for line in lines if " submodule update " in f" {line} "]
  problems = []
  if len(fetches) != 1:
    problems.append(f"expected exactly one git fetch in op_switch, found {len(fetches)}")
  if len(updates) != 1:
    problems.append(f"expected exactly one git submodule update in op_switch, found {len(updates)}")
  if len(fetches) == 1:
    for flag in ("-c pack.threads=1", "-c core.deltaBaseCacheLimit=32m", "--no-recurse-submodules"):
      if flag not in fetches[0]:
        problems.append(f"git fetch in op_switch is missing {flag}")
  if len(updates) == 1:
    if "-c pack.threads=1" not in updates[0]:
      problems.append("git submodule update in op_switch is missing -c pack.threads=1")
    if not re.search(r"--jobs[= ]1(\s|$)", updates[0]):
      problems.append("git submodule update in op_switch is missing --jobs 1")
  return problems


def engage_speed_problems(src):
  tree = ast.parse(src)
  funcs = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "initialize_v_cruise"]
  if len(funcs) != 1:
    return [f"expected exactly one initialize_v_cruise, found {len(funcs)}"]
  names = {n.id for n in ast.walk(funcs[0]) if isinstance(n, ast.Name)}
  problems = []
  if "V_CRUISE_INITIAL_EXPERIMENTAL_MODE" in names:
    problems.append("initialize_v_cruise uses V_CRUISE_INITIAL_EXPERIMENTAL_MODE")
  if "experimental_mode" in names:
    problems.append("initialize_v_cruise depends on experimental_mode")
  if "V_CRUISE_INITIAL" not in names:
    problems.append("initialize_v_cruise does not use V_CRUISE_INITIAL")
  return problems


def test_long_control_state_assigned_once_after_loc_update():
  assert long_control_state_problems(read(CONTROLSD)) == []


def test_op_switch_keeps_low_memory_flags():
  assert op_switch_problems(read(OP_SH)) == []


def test_engage_speed_ignores_experimental_mode():
  assert engage_speed_problems(read(CRUISE)) == []


LCS_LINE = "    actuators.longControlState = self.LoC.long_control_state\n"
LCS_MARKER = "    # accel PID loop\n"


def test_mutation_controlsd_line_moved():
  src = read(CONTROLSD)
  assert src.count(LCS_LINE) == 1
  assert LCS_MARKER in src
  mutated = src.replace(LCS_LINE, "").replace(LCS_MARKER, LCS_LINE + LCS_MARKER)
  assert long_control_state_problems(mutated)


def test_mutation_controlsd_line_deleted():
  src = read(CONTROLSD)
  assert src.count(LCS_LINE) == 1
  assert long_control_state_problems(src.replace(LCS_LINE, ""))


def test_mutation_controlsd_line_duplicated():
  src = read(CONTROLSD)
  assert src.count(LCS_LINE) == 1
  assert long_control_state_problems(src.replace(LCS_LINE, LCS_LINE + LCS_LINE))


def test_mutation_op_fetch_threads_removed():
  src = read(OP_SH)
  assert "git -c pack.threads=1 " in src
  assert op_switch_problems(src.replace("git -c pack.threads=1 ", "git ", 1))


def test_mutation_op_update_threads_removed():
  src = read(OP_SH)
  head, sep, tail = src.rpartition("git -c pack.threads=1 ")
  assert sep
  assert op_switch_problems(head + "git " + tail)


def test_mutation_op_jobs_removed():
  src = read(OP_SH)
  assert "--jobs 1 " in src
  assert op_switch_problems(src.replace("--jobs 1 ", ""))


def test_mutation_op_no_recurse_removed():
  src = read(OP_SH)
  assert " --no-recurse-submodules" in src
  assert op_switch_problems(src.replace(" --no-recurse-submodules", ""))


def test_mutation_cruise_experimental_jump():
  src = read(CRUISE)
  old = "    initial = V_CRUISE_INITIAL\n"
  assert src.count(old) == 1
  new = "    initial = V_CRUISE_INITIAL_EXPERIMENTAL_MODE if experimental_mode and not dynamic_experimental_control else V_CRUISE_INITIAL\n"
  assert engage_speed_problems(src.replace(old, new))
