"""RehkopfPilot onroad status pills: what each row says for a given state (pure logic, no window)."""
import copy

import pytest

from openpilot.selfdrive.ui.sunnypilot.mici.onroad.pill_fit import fit_rows
from openpilot.selfdrive.ui.sunnypilot.mici.onroad.status_pills import pill_rows, PillInputs


def texts(p: PillInputs):
  return [[t for t, _ in row] for row in pill_rows(p)]


@pytest.mark.parametrize("p, want", [
  (PillInputs(op_long=False), [["STOCK ACC"]]),
  (PillInputs(op_long=True), [["OP LONG"]]),
  (PillInputs(op_long=True, experimental=True), [["OP LONG"], ["EXP"]]),
  (PillInputs(op_long=True, experimental=True, dec_enabled=True, dec_active=True), [["OP LONG"], ["DEC•ACC"]]),
  (PillInputs(op_long=True, experimental=True, dec_enabled=True, dec_active=True, dec_blended=True, dec_reason="stopAhead"),
   [["OP LONG"], ["STOP AHEAD", "DEC•EXP"]]),
  (PillInputs(op_long=True, experimental=True, dec_enabled=True, dec_active=True, dec_blended=True, dec_reason="curve"),
   [["OP LONG"], ["CURVE", "DEC•EXP"]]),
  (PillInputs(op_long=True, experimental=True, dec_enabled=True, dec_active=True, dec_blended=True, dec_reason="none"),
   [["OP LONG"], ["DEC•EXP"]]),
  (PillInputs(op_long=True, lead_dist=42.0, v_ego=20.0), [["2.1s", "OP LONG"]]),
  (PillInputs(op_long=True, lead_dist=5.0, v_ego=0.0), [["16ft", "OP LONG"]]),
  (PillInputs(op_long=True, lead_dist=5.0, v_ego=0.0, metric=True), [["5m", "OP LONG"]]),
  (PillInputs(op_long=True, lead_dist=42.0, v_ego=20.0, load_preset=1), [["FAMILY", "2.1s", "OP LONG"]]),
  (PillInputs(op_long=True, load_preset=2), [["LUGGAGE", "OP LONG"]]),
  (PillInputs(op_long=False, experimental=True, dec_enabled=True, dec_active=True), [["STOCK ACC"]]),
])
def test_pill_rows(p, want):
  assert texts(p) == want


def fake(text):
  return 16 * len(text) + 20


GAP = 6


def fitted_texts(rows_texts, max_width):
  rows = [[(t, None) for t in row] for row in rows_texts]
  return [[t for t, _ in row] for row in fit_rows(rows, max_width, fake, GAP)]


@pytest.mark.parametrize("rows_texts, max_width, want", [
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
])
def test_fit_rows(rows_texts, max_width, want):
  assert fitted_texts(rows_texts, max_width) == want


def test_fit_rows_keeps_overwide_pill():
  assert fitted_texts([["STOCK ACC"]], 100) == [["STOCK ACC"]]


def test_fit_rows_does_not_mutate():
  rows = [[("LUGGAGE", None), ("2.1s", None), ("OP LONG", None)], [("STOP AHEAD", None), ("DEC•EXP", None)]]
  before = copy.deepcopy(rows)
  fit_rows(rows, 251, fake, GAP)
  assert rows == before
