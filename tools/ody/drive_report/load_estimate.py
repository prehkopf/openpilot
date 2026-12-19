#!/usr/bin/env python3
# Report-only: estimate the van load from logged drives. Fits the plant (fit_plant.py) at a fixed 0.5 s delay and prints, per route,
# the logged OdysseyLoadPreset, fit samples, rmse, c_gas and b, c_gas relative to the empty van, and the nearest preset by ODYSSEY_LOAD_FACTORS.
# usage: load_estimate.py <route prefix> [<route prefix> ...]
# Note: only the route's first initData is read, so a preset change mid-drive is not visible.
# Writes no params and no files.
import glob
import math
import os
import re
import sys
from pathlib import Path
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fit_plant

C_GAS_EMPTY = 0.00111  # README section 5, empty-van fit
DELAY_S = 0.5
MIN_SAMPLES = 3000  # about 30 s of engaged gas at 100 Hz carOutput
PRESET_LABELS = {0: "empty", 1: "family", 2: "family + luggage"}


def preset_from_init(init):
  for e in init.params.entries:
    key = e.key.decode(errors="replace") if isinstance(e.key, bytes) else e.key
    if key != "OdysseyLoadPreset":
      continue
    value = e.value
    if isinstance(value, bytes):
      value = value.decode(errors="replace")
    try:
      return int(value)
    except (TypeError, ValueError):
      return None
  return None


def read_preset(rlog_path):
  from openpilot.tools.lib.logreader import LogReader
  for m in LogReader(rlog_path):
    if m.which() == "initData":
      return preset_from_init(m.initData)
  return None


def nearest_preset(c_gas, factors, c_gas_empty=C_GAS_EMPTY):
  if c_gas is None or not math.isfinite(c_gas) or c_gas <= 0 or len(factors) == 0:
    return None
  needed = c_gas_empty / c_gas
  return min(range(len(factors)), key=lambda i: abs(needed - factors[i]))


def estimate(d, factors):
  est = {"n": 0, "rmse": None, "c_gas": None, "b": None, "rel": None, "nearest": None}
  if len(d) < 2:
    return est
  dt = np.median(np.diff(d[:, 0]))
  with np.errstate(all="ignore"):
    coef, rmse, n = fit_plant.fit(d, dt, DELAY_S)
  est["n"] = int(n)
  if n < 4:
    return est
  est["rmse"] = float(rmse)
  est["c_gas"] = float(coef[0])
  est["b"] = float(coef[3])
  est["rel"] = est["c_gas"] / C_GAS_EMPTY
  if n >= MIN_SAMPLES:
    est["nearest"] = nearest_preset(est["c_gas"], factors)
  return est


def _f(x, fmt):
  return "-" if x is None else format(x, fmt)


def format_line(route, preset, est):
  if preset is None:
    p = "preset ? (not in initData)"
  else:
    p = f"preset {preset} ({PRESET_LABELS.get(preset, '?')})"
  c = "-" if est["c_gas"] is None else f"{est['c_gas'] * 1000:.3f}/1000cnt ({_f(est['rel'], '.2f')}x empty)"
  if est["n"] < MIN_SAMPLES:
    near = f"nearest - (under {MIN_SAMPLES} samples)"
  elif est["nearest"] is None:
    near = "nearest -"
  else:
    near = f"nearest {est['nearest']} ({PRESET_LABELS.get(est['nearest'], '?')})"
  return f"{route} | {p} | samples {est['n']} | rmse {_f(est['rmse'], '.3f')} | c_gas {c} | b {_f(est['b'], '.2f')} | {near}"


def main(argv):
  if not argv:
    sys.exit("usage: load_estimate.py <route prefix> [<route prefix> ...]")
  from opendbc.car.honda.carcontroller import ODYSSEY_LOAD_FACTORS
  for prefix in argv:
    route = os.path.basename(prefix.rstrip("/\\"))
    files = sorted(glob.glob(f"{prefix}--*/rlog.zst"), key=lambda f: int(re.search(r"--(\d+)[\\/]rlog\.zst$", f).group(1)))
    if not files:
      print(f"{route} | no rlogs")
      continue
    preset = read_preset(files[0])
    d = fit_plant.load(files)
    print(format_line(route, preset, estimate(d, ODYSSEY_LOAD_FACTORS)))


if __name__ == "__main__":
  main(sys.argv[1:])
