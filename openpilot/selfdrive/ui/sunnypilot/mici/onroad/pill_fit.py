"""Pure row-fitting for the onroad status pills: wrap the leftmost pills of a too-wide row onto rows below."""
from collections.abc import Callable, Sequence
from typing import Any


def row_width(row: Sequence[tuple[str, Any]], measure: Callable[[str], float], gap: float) -> float:
  if not row:
    return 0
  return sum(measure(text) for text, _ in row) + gap * (len(row) - 1)


def fit_rows(rows: Sequence[Sequence[tuple[str, Any]]], max_width: float, measure: Callable[[str], float], gap: float) -> list[list]:
  """The leftmost pills of a too-wide row wrap onto rows below, so a right-aligned row never runs past the left edge."""
  out: list[list] = []
  for row in rows:
    if not row or row_width(row, measure, gap) <= max_width:
      out.append(list(row))
      continue
    start = len(row) - 1  # the rightmost pill is always kept
    while start > 0 and row_width(row[start - 1:], measure, gap) <= max_width:
      start -= 1
    out.append(list(row[start:]))
    if start > 0:
      out.extend(fit_rows([row[:start]], max_width, measure, gap))
  return out
