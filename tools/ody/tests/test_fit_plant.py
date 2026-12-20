"""Synthetic-only coverage of the offline longitudinal plant fitting tool."""
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fit_plant


COEF = np.array([0.00111, 0.183, -0.000345, 0.88])


def drive():
  rng = np.random.default_rng(85)
  n = 1200
  t = np.arange(n) * 0.01
  gas = rng.uniform(100, 1000, n)
  v = rng.uniform(5, 25, n)
  pitch = rng.uniform(-0.1, 0.1, n)
  aego = np.zeros(n)
  aego[50:] = (COEF[0] * gas + COEF[1] + COEF[2] * v**2 - COEF[3] * fit_plant.G * np.sin(pitch))[:-50]
  return np.column_stack([t, gas, aego, v, pitch, np.ones(n), np.zeros(n), np.zeros(n)])


def test_recovers_plant_and_best_delay(monkeypatch, capsys):
  rows = drive()
  coef, rmse, n = fit_plant.fit(rows, 0.01, 0.5)
  np.testing.assert_allclose(coef, COEF, atol=1e-10)
  assert rmse < 1e-10 and n == len(rows) - 50
  monkeypatch.setattr(fit_plant, "load", lambda paths: rows)
  fit_plant.main(["synthetic"])
  out = capsys.readouterr().out
  assert "BEST delay 0.5s" in out
  assert "PLANT 0.5,0.00111,0.183,-0.000345,0.88" in out


def test_ignores_pedal_and_inactive_samples():
  rows = drive()
  for i, column, flag in [(0, 5, 0), (1, 6, 1), (2, 7, 1)]:
    rows[i::7, column] = flag
    rows[i::7, 1] = 1e6
  coef, rmse, n = fit_plant.fit(rows, 0.01, 0.5)
  np.testing.assert_allclose(coef, COEF, atol=1e-10)
  assert rmse < 1e-10 and 100 < n < len(rows) - 50


@pytest.mark.parametrize("kind", ["empty", "short", "filtered", "undersampled", "nonfinite"])
def test_no_qualifying_fit(monkeypatch, capsys, kind):
  rows = drive()
  if kind == "empty":
    rows = rows[:0]
  elif kind == "short":
    rows = rows[:10]
  elif kind == "filtered":
    rows[:, 5] = 0
  elif kind == "nonfinite":
    rows[:, 2] = np.nan
  else:
    rows[:, 5] = 0
    rows[:99, 5] = 1
  monkeypatch.setattr(fit_plant, "load", lambda paths: rows)
  with pytest.raises(SystemExit, match="no engaged, pedal-free gas samples"):
    fit_plant.main(["synthetic"])
  assert "PLANT" not in capsys.readouterr().out


def test_segment_paths_sorted_numerically(monkeypatch):
  paths = ["b--10/rlog.zst", "a--10", "b--2/rlog.zst", "a--2"]

  def load(sorted_paths):
    assert sorted_paths == ["a--2", "a--10", "b--2/rlog.zst", "b--10/rlog.zst"]
    return drive()

  monkeypatch.setattr(fit_plant, "load", load)
  fit_plant.main(paths)
