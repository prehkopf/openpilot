# Render the comma four settings home and every settings group page to PNG contact sheets (PC, offscreen).
# usage (via run_py.sh): settings_render.py <out dir>
import os
import sys
import time

OUT = sys.argv[1]
os.makedirs(OUT, exist_ok=True)
from openpilot.common.prefix import OpenpilotPrefix
PREFIX = OpenpilotPrefix()
PREFIX.__enter__()

import pyray as rl

rl.set_config_flags(rl.ConfigFlags.FLAG_WINDOW_HIDDEN)
os.environ["OFFSCREEN"] = "1"
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app, FONT_SCALE

gui_app.init_window("settings", fps=60)
from openpilot.selfdrive.ui.mici.widgets.button import BigButton
from openpilot.selfdrive.ui.sunnypilot.mici.layouts.settings import SettingsLayoutSP
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.lib.wrap_text import wrap_text
from label_fit import check_label

W, H = gui_app.width, gui_app.height
problems = []
checked = 0


def check_labels(widget, name):
  # measure every label line on every visible BigButton card against the card and its icon
  global checked
  for item in widget._scroller.items:
    if not item.is_visible or not isinstance(item, BigButton) or not item.text:
      continue
    size = item._get_label_font_size()
    font = item._label._font
    spacing = item._label._spacing_pixels
    width = item._title_width_hint()
    lines = wrap_text(font, item.text, size, width, spacing)

    def measure(t, font=font, size=size, spacing=spacing):
      if not t:
        return (0, size * FONT_SCALE)
      v = measure_text_cached(font, t, size, spacing)
      return (v.x, v.y)

    icon = item._txt_icon
    checked += 1
    for entry in check_label(lines, measure, card_w=item.rect.width, card_h=item.rect.height,
                             pad_x=item.LABEL_HORIZONTAL_PADDING, pad_y=item.LABEL_VERTICAL_PADDING,
                             width_hint=width, line_height=item._label._line_height, top_aligned=bool(item.value),
                             icon_w=icon.width if icon else 0, icon_h=icon.height if icon else 0):
      problems.append((name, item.text, *entry))


def frames(widget, name):
  # one wide offscreen canvas holding the whole page, so every card shows in full
  widget.set_rect(rl.Rectangle(0, 0, W, H))
  widget.show_event()
  for _ in range(5):
    ui_state.update()
    widget.render(rl.Rectangle(0, 0, W, H))
  width = int(max(W, widget._scroller.content_size + 60))
  tex = rl.load_render_texture(width, H)
  for _ in range(40):
    ui_state.update()
    rl.begin_texture_mode(tex)
    rl.clear_background(rl.BLACK)
    widget.render(rl.Rectangle(0, 0, width, H))
    rl.end_texture_mode()
    time.sleep(0.003)
  img = rl.load_image_from_texture(tex.texture)
  rl.image_flip_vertical(img)
  rl.export_image(img, f"{OUT}/{name}.png")
  labels = [getattr(getattr(i, "_label", None), "text", None) or type(i).__name__ for i in widget._scroller.items if i.is_visible]
  print(f"{name}: {labels}")
  check_labels(widget, name)


ui_state.update_params()  # the UI main loop does this at startup (sets always_offroad etc.)
home = SettingsLayoutSP()
frames(home, "0_home")
# every labelled card on the home screen opens a group page; follow the home order, name files by label
groups = [i for i in home._scroller.items if getattr(getattr(i, "_label", None), "text", "")]
for n, btn in enumerate(groups, 1):
  name = f"{n}_" + "".join(c if c.isalnum() else "_" for c in btn._label.text.replace("\n", " ")).strip("_")
  pushed = []
  orig = gui_app.push_widget
  gui_app.push_widget = pushed.append
  btn._click_callback()
  gui_app.push_widget = orig
  frames(pushed[0], name)

for page, text, n, line, px, reason in problems:
  print(f"LABEL OVERFLOW  {page}: '{text.replace(chr(10), ' / ')}' line {n} '{line}': {px} px over ({reason})")
if problems:
  print(f"settings labels: {len(problems)} problem(s); see the PNGs in {OUT}")
  sys.exit(1)
print(f"settings labels: {checked} cards checked, all fit")
