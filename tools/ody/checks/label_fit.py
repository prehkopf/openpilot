# Pure-Python check that a settings card label fits its card (no pyray, no openpilot imports).
# Rules mirror the UI code:
#   openpilot/selfdrive/ui/mici/widgets/button.py, BigButton (lines 139-292):
#     label rect = x pad_x, y pad_y, width _title_width_hint(), height card_h - 2*pad_y;
#     TOP-aligned when the card has a value, BOTTOM-aligned otherwise (_update_label_layout, 204-209);
#     the icon is drawn top right: left edge card_w - 30 - icon_w, top 30, bottom 30 + icon_h.
#   openpilot/system/ui/widgets/label.py, UnifiedLabel._render (461-540):
#     with cum = 0, a line needs size.y * line_height; if cum + need > label height and a line is already
#     visible, that line and all later ones are dropped and the last visible line ends in "...".
#     Total height = sizes[0].y + sum(later sizes.y * line_height); TOP: start_y = rect.y,
#     BOTTOM: start_y = rect.y + rect.height - total; line i starts at start_y + sum(sizes[j].y * line_height, j < i).
# Icon rule (planning decision): a line is "at the icon's height" when its vertical middle
# (line_top + height / 2) falls within [30, 30 + icon_h]. Full line boxes would wrongly count the
# second line of "screen\n& alerts" as next to the icon.
import math

ICON_MARGIN = 30


def check_label(lines, measure, *, card_w, card_h, pad_x, pad_y, width_hint, line_height, top_aligned, icon_w=0, icon_h=0):
  """Return (line_number_1_based, line_text, overflow_px_rounded_up, reason) per problem; [] means it fits."""
  label_h = card_h - 2 * pad_y
  sizes = [measure(t) for t in lines]

  visible = 0
  cum = 0.0
  for _, h in sizes:
    need = h * line_height
    if cum + need > label_h and visible > 0:
      break
    cum += need
    visible += 1
  cut = list(lines[visible:])

  total = 0.0
  for i in range(visible):
    total += sizes[i][1] if i == 0 else sizes[i][1] * line_height
  start_y = pad_y if top_aligned else pad_y + label_h - total

  icon_limit = card_w - ICON_MARGIN - icon_w - pad_x

  def allowed_for(i):
    top = start_y + sum(sizes[j][1] * line_height for j in range(i))
    mid = top + sizes[i][1] / 2
    if icon_w and ICON_MARGIN <= mid <= ICON_MARGIN + icon_h:
      return min(width_hint, icon_limit), True
    return width_hint, False

  problems = []
  for i in range(visible):
    allowed, near_icon = allowed_for(i)
    w = sizes[i][0]
    if w > allowed:
      reason = "runs into the icon" if near_icon and allowed < width_hint else "wider than the card"
      problems.append((i + 1, lines[i], math.ceil(w - allowed), reason))

  if cut:
    last = visible - 1
    allowed, _ = allowed_for(last)
    full = measure(lines[last] + " " + " ".join(cut))[0]
    problems.append((last + 1, lines[last], math.ceil(full - allowed), f"cut to '...' ({len(cut)} more line(s) don't fit)"))
  return problems
