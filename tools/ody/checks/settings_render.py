# Render the comma four settings home and every settings group page to PNG contact sheets (PC, offscreen).
# Also renders every page opened from a page group plus fork_select/fork_branch (no network), and supports
# SETTINGS_RENDER_SELFTEST_CRASH=<png name> to prove a render crash fails the run.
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
from openpilot.selfdrive.ui.sunnypilot.mici.layouts.settings_groups import PagesGroup
from openpilot.selfdrive.ui.mici.layouts.settings import software
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.lib.wrap_text import wrap_text
from label_fit import check_label

FAKE_BRANCHES = {"ody-next", "ody-test", "sp-honda-202607", "ody-op", "release-mici", "nightly"}
# no network: the branch page asks GitHub which branches exist
software.ls_remote_branches = lambda url, timeout=20.0: set(FAKE_BRANCHES)

W, H = gui_app.width, gui_app.height
problems = []
checked = 0


def check_labels(widget, name):
  # measure every label line on every visible BigButton card against the card and its icon
  global checked
  scroller = getattr(widget, "_scroller", None)
  for item in scroller.items if scroller else []:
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
  if os.environ.get("SETTINGS_RENDER_SELFTEST_CRASH") == name:
    # proves a render crash fails settings_ui
    def crash(rect):
      raise RuntimeError(f"selftest crash in {name}")
    widget._render = crash
  scroller = getattr(widget, "_scroller", None)
  # one wide offscreen canvas holding the whole page, so every card shows in full
  widget.set_rect(rl.Rectangle(0, 0, W, H))
  widget.show_event()
  for _ in range(5):
    ui_state.update()
    widget.render(rl.Rectangle(0, 0, W, H))
  width = int(max(W, scroller.content_size + 60)) if scroller else W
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
  labels = [getattr(getattr(i, "_label", None), "text", None) or type(i).__name__ for i in scroller.items if i.is_visible] if scroller else []
  print(f"{name}: {labels}")
  check_labels(widget, name)


def slug(text):
  return "".join(c if c.isalnum() else "_" for c in text.replace("\n", " ")).strip("_")


def opened(btn):
  # click a button with push_widget swapped out; exactly one page must be pushed
  pushed = []
  orig = gui_app.push_widget
  gui_app.push_widget = pushed.append
  try:
    btn._click_callback()
  finally:
    gui_app.push_widget = orig
  if len(pushed) != 1:
    label = getattr(getattr(btn, "_label", None), "text", None) or type(btn).__name__
    raise RuntimeError(f"{label}: pushed {len(pushed)} widgets, expected 1")
  return pushed[0]


ui_state.update_params()  # the UI main loop does this at startup (sets always_offroad etc.)
home = SettingsLayoutSP()
frames(home, "0_home")
# every labelled card on the home screen opens a group page; follow the home order, name files by label
groups = [i for i in home._scroller.items if getattr(getattr(i, "_label", None), "text", "")]
software_page = None
for n, btn in enumerate(groups, 1):
  name = f"{n}_{slug(btn._label.text)}"
  page = opened(btn)
  frames(page, name)
  if isinstance(page, software.SoftwareLayoutMici):
    software_page = page
  if isinstance(page, PagesGroup):
    entries = [i for i in page._scroller.items if getattr(getattr(i, "_label", None), "text", "") and i._click_callback]
    for m, item in enumerate(entries, 1):
      sub = opened(item)
      frames(sub, f"{name}_{m}_{slug(item._label.text)}")
      if isinstance(sub, software.SoftwareLayoutMici):
        software_page = sub

# the branch switcher: fork list, then one fork's branches
if software_page is None:
  raise RuntimeError("no SoftwareLayoutMici page found")
target_btn = next((i for i in software_page._scroller.items if isinstance(i, software.TargetBranchButton)), None)
if target_btn is None:
  raise RuntimeError("no TargetBranchButton in the software page")
fork_select = opened(target_btn)
if not isinstance(fork_select, software.ForkSelectPage):
  raise RuntimeError(f"target branch opened {type(fork_select).__name__}, expected ForkSelectPage")
frames(fork_select, "fork_select")
fork_branch = opened(fork_select._scroller.items[0])
if not isinstance(fork_branch, software.ForkBranchPage):
  raise RuntimeError(f"fork button opened {type(fork_branch).__name__}, expected ForkBranchPage")
if not fork_branch._done.wait(5):
  raise RuntimeError("branch fetch did not finish")
assert fork_branch._result == FAKE_BRANCHES, f"branch result {fork_branch._result} != {FAKE_BRANCHES}"
frames(fork_branch, "fork_branch")

for page, text, n, line, px, reason in problems:
  print(f"LABEL OVERFLOW  {page}: '{text.replace(chr(10), ' / ')}' line {n} '{line}': {px} px over ({reason})")
if problems:
  print(f"settings labels: {len(problems)} problem(s); see the PNGs in {OUT}")
  sys.exit(1)
print(f"settings labels: {checked} cards checked, all fit")
