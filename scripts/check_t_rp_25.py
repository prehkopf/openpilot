# Ticket check for T-RP-25: status pill fitting (standard library only, runs on Windows).
import ast
import copy
import importlib.util
import pathlib
import sys

ONROAD = pathlib.Path("openpilot/selfdrive/ui/sunnypilot/mici/onroad")
FIT = ONROAD / "pill_fit.py"
PILLS = ONROAD / "status_pills.py"
TEST = pathlib.Path("openpilot/selfdrive/ui/tests/test_status_pills.py")
CHECK = pathlib.Path("tools/ody/checks/status_pills_fit.py")
PREPUSH = pathlib.Path("tools/ody/prepush.sh")
FIT_MOD = "openpilot.selfdrive.ui.sunnypilot.mici.onroad.pill_fit"
GAP = 6

CASES = [
  ([["LUGGAGE", "2.1s", "STOCK ACC"]], 251, [["STOCK ACC"], ["LUGGAGE", "2.1s"]]),
  ([["LUGGAGE", "2.1s", "STOCK ACC"]], 452, [["LUGGAGE", "2.1s", "STOCK ACC"]]),
  ([["STOP AHEAD", "DEC•EXP"]], 251, [["DEC•EXP"], ["STOP AHEAD"]]),
  ([["STOP AHEAD", "DEC•EXP"]], 452, [["STOP AHEAD", "DEC•EXP"]]),
  ([["COLLISION", "DEC•EXP"]], 251, [["DEC•EXP"], ["COLLISION"]]),
  ([["COLLISION", "DEC•EXP"]], 452, [["COLLISION", "DEC•EXP"]]),
  ([["LUGGAGE", "2.1s", "OP LONG"], ["STOP AHEAD", "DEC•EXP"]], 251, [["2.1s", "OP LONG"], ["LUGGAGE"], ["DEC•EXP"], ["STOP AHEAD"]]),
  ([["CURVE", "EXP", "OP"]], 100, [["OP"], ["EXP"], ["CURVE"]]),
  ([["LUGGAGE", "2.1s"]], 222, [["LUGGAGE", "2.1s"]]),
  ([["LUGGAGE", "2.1s"]], 221, [["2.1s"], ["LUGGAGE"]]),
  ([["STOCK ACC"]], 100, [["STOCK ACC"]]),
]


def fake(text):
  return 16 * len(text) + 20


def parse(path, fails):
  try:
    src = path.read_text(encoding="utf-8")
    return src, ast.parse(src)
  except (OSError, SyntaxError) as e:
    fails.append(f"{path}: cannot read/parse: {e}")
    return None, None


def imports_name(tree, module, name):
  return any(isinstance(n, ast.ImportFrom) and n.module == module and any(a.name == name for a in n.names) for n in ast.walk(tree))


def main():
  fails = []

  try:
    spec = importlib.util.spec_from_file_location("pill_fit", FIT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for rows_texts, width, want in CASES:
      rows = [[(t, None) for t in row] for row in rows_texts]
      got = [[t for t, _ in row] for row in mod.fit_rows(rows, width, fake, GAP)]
      if got != want:
        fails.append(f"fit_rows({rows_texts}, {width}) = {got}, want {want}")
    rows = [[("LUGGAGE", None), ("2.1s", None), ("OP LONG", None)], [("STOP AHEAD", None), ("DEC•EXP", None)]]
    before = copy.deepcopy(rows)
    mod.fit_rows(rows, 251, fake, GAP)
    if rows != before:
      fails.append("fit_rows mutated its input")
    if mod.row_width([], fake, GAP) != 0 or mod.row_width([("OP", None), ("EXP", None)], fake, GAP) != 52 + 68 + GAP:
      fails.append("row_width wrong")
  except Exception as e:
    fails.append(f"{FIT}: cannot load or run: {e!r}")

  _, tree = parse(PILLS, fails)
  if tree is not None:
    if not imports_name(tree, FIT_MOD, "fit_rows"):
      fails.append(f"{PILLS}: fit_rows not imported from {FIT_MOD}")
    ok = False
    for fn in ast.walk(tree):
      if isinstance(fn, ast.FunctionDef) and fn.name == "draw_rows":
        for c in ast.walk(fn):
          if isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id == "fit_rows" and len(c.args) >= 2 \
              and ast.unparse(c.args[1]) == "rect.width - 2 * MARGIN":
            ok = True
    if not ok:
      fails.append(f"{PILLS}: draw_rows does not call fit_rows(rows, rect.width - 2 * MARGIN, ...)")

  _, tree = parse(TEST, fails)
  if tree is not None:
    funcs = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    for name in ("test_pill_rows", "test_fit_rows", "test_fit_rows_keeps_overwide_pill", "test_fit_rows_does_not_mutate"):
      if name not in funcs:
        fails.append(f"{TEST}: missing {name}")
    if not imports_name(tree, FIT_MOD, "fit_rows"):
      fails.append(f"{TEST}: fit_rows not imported from {FIT_MOD}")

  src, tree = parse(CHECK, fails)
  if tree is not None:
    for word in ("FLAG_WINDOW_HIDDEN", "PANEL_WIDTH", "SIDE_PANEL_WIDTH", "fit_rows", "draw_rows"):
      if word not in src:
        fails.append(f"{CHECK}: missing {word}")

  try:
    lines = [ln.strip() for ln in PREPUSH.read_text(encoding="utf-8").splitlines()]
    if "step pills_ui python tools/ody/checks/status_pills_fit.py" not in lines:
      fails.append(f"{PREPUSH}: pills_ui step missing")
  except OSError as e:
    fails.append(f"{PREPUSH}: cannot read: {e}")

  for f in fails:
    print(f)
  if fails:
    return 1
  print("ok")
  return 0


if __name__ == "__main__":
  sys.exit(main())
