from unittest.mock import Mock, patch

import pyray as rl

from openpilot.selfdrive.ui.mici.layouts import offroad_alerts


def test_long_offroad_alert_preserves_all_text_and_icon_space():
  alert = offroad_alerts.AlertData("long", "Check the device. More details are available below.", 1, visible=True)
  with patch.object(offroad_alerts.gui_app, "texture"), patch.object(offroad_alerts, "UnifiedLabel") as label:
    title, body = Mock(), Mock()

    def make_label(**kwargs):
      return title if kwargs["font_size"] == 32 else body

    # The two labels deliberately report content taller than the old 324px card.
    label.side_effect = make_label
    title.get_content_height.return_value = 39.5
    body.get_content_height.return_value = 363.5
    item = offroad_alerts.AlertItem(alert)

    assert item.rect.height == 483
    with (patch.object(rl, "draw_rectangle_rounded"), patch.object(rl, "draw_texture_ex")):
      item._render(None)
    title_rect = title.render.call_args.args[0]
    body_rect = body.render.call_args.args[0]
    assert title_rect.x + title_rect.width <= item.ALERT_WIDTH - item.ALERT_PADDING - item.ICON_SIZE - item.ICON_MARGIN
    assert body_rect.width == title_rect.width
    assert body_rect.y == title_rect.y + title_rect.height + item.TITLE_BODY_SPACING
    assert body_rect.height == 363.5
    assert body_rect.y + body_rect.height <= item.rect.height - item.ALERT_PADDING


def test_hidden_offroad_alert_draws_nothing():
  with patch.object(offroad_alerts.gui_app, "texture"), patch.object(offroad_alerts, "UnifiedLabel"):
    item = offroad_alerts.AlertItem(offroad_alerts.AlertData("inactive", "Check the device.", 1))
  assert not item.is_visible
  with patch.object(rl, "draw_rectangle_rounded") as background:
    item._render(None)
  background.assert_not_called()
