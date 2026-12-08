# Check that every onroad status pill layout fits beside the navigation panel and the side panel (real font, PC, offscreen).
# usage (via run_py.sh): status_pills_fit.py
import itertools
import os
import sys
from collections import Counter

from openpilot.common.prefix import OpenpilotPrefix
PREFIX = OpenpilotPrefix()
PREFIX.__enter__()

import pyray as rl

rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
os.environ["OFFSCREEN"] = "1"
from openpilot.system.ui.lib.application import gui_app

gui_app.init_window("pills", fps=60)
from openpilot.selfdrive.ui.sunnypilot.mici.onroad.status_pills import pill_rows, PillInputs, REASONS, StatusPills, MARGIN, GAP
from openpilot.selfdrive.ui.sunnypilot.mici.onroad.pill_fit import fit_rows, row_width
from openpilot.selfdrive.ui.mici.onroad.navigation import PANEL_WIDTH
from openpilot.selfdrive.ui.mici.onroad import SIDE_PANEL_WIDTH

if gui_app.width != 536:
  print(f"FAIL: window width is {gui_app.width}, expected 536")
  sys.exit(1)
WIDTHS = [gui_app.width - PANEL_WIDTH, gui_app.width - SIDE_PANEL_WIDTH]
print(f"view widths: {WIDTHS}")

layouts = {}
for op_long, exp, dec, reason, lead, metric, load in itertools.product(
    [False, True], [False, True], [(False, False, False), (True, True, False), (True, True, True)],
    list(REASONS) + ["none"], [(None, 0), (42.0, 20.0), (99.9, 1.1), (200.0, 0.0)], [False, True], [0, 1, 2]):
  p = PillInputs(op_long=op_long, experimental=exp, dec_enabled=dec[0], dec_active=dec[1], dec_blended=dec[2], dec_reason=reason,
                 lead_dist=lead[0], v_ego=lead[1], metric=metric, load_preset=load)
  rows = pill_rows(p)
  layouts.setdefault(tuple(tuple(t for t, _ in row) for row in rows), rows)
print(f"{len(layouts)} distinct layouts")

pills = StatusPills()
failures = []
recorded = []
orig_draw = rl.draw_rectangle_rounded


def recorder(rec, *args):
  recorded.append((rec.x, rec.width))
  return orig_draw(rec, *args)


for W in WIDTHS:
  limit = W - 2 * MARGIN
  widest = 0.0
  tex = rl.load_render_texture(W, gui_app.height)
  for key, rows in layouts.items():
    fitted = fit_rows(rows, limit, pills._pill_width, GAP)
    for row in fitted:
      widest = max(widest, row_width(row, pills._pill_width, GAP))
    if any(row_width(row, pills._pill_width, GAP) > limit for row in fitted):
      failures.append((W, key, "row wider than the view"))
    if Counter(t for row in fitted for t, _ in row) != Counter(t for row in rows for t, _ in row):
      failures.append((W, key, "pills lost or added"))
    recorded.clear()
    rl.draw_rectangle_rounded = recorder
    try:
      rl.begin_texture_mode(tex)
      rl.clear_background(rl.BLACK)
      pills.draw_rows(rl.Rectangle(0, 0, W, gui_app.height), rows)
      rl.end_texture_mode()
    finally:
      rl.draw_rectangle_rounded = orig_draw
    if len(recorded) != sum(len(r) for r in rows):
      failures.append((W, key, f"drew {len(recorded)} pills, expected {sum(len(r) for r in rows)}"))
    if any(x < MARGIN - 0.5 or x + w > W - MARGIN + 0.5 for x, w in recorded):
      failures.append((W, key, "pill drawn outside the margins"))
  print(f"width {W}: widest fitted row {widest:.1f} px of {limit}")

for W, key, why in failures:
  print(f"FAIL: {W} {[list(r) for r in key]} ({why})")
if failures:
  sys.exit(1)
print("ok")
