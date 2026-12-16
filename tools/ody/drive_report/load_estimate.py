#!/usr/bin/env python3
# Van load estimate per drive: fit the van's gas response (fit_plant.py) and compare it with the logged load preset.
# One line per route: OdysseyLoadPreset at the start of the route, samples used, rmse, c_gas and b at the 0.5 s delay,
# c_gas relative to the empty-van fit, and the nearest preset by ODYSSEY_LOAD_FACTORS.
# Report only: it reads rlogs and prints. It sets no params and changes no controller constant.
# usage: load_estimate.py <route prefix> [<route prefix> ...] [--min-samples N]
#   route prefix = rlogs/<route>, without the segment number, e.g. ~/rlogs/00000008--83edc4fea4
import ast
import glob
import importlib.util
import os
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fit_plant

PRESET_PARAM = "OdysseyLoadPreset"
DELAY_S = 0.5  # the van's fitted delay (README section 5); the same delay the load presets are tuned at
EMPTY_C_GAS = 0.00111  # empty-van fit, routes 7 and 8 (tools/ody/README.md section 5), m/s^2 per gas count
MIN_SAMPLES = 3000  # engaged, pedal-free gas samples used by the fit: 30 s at 100 Hz. Below this, no suggestion.


def load_factors():
  """ODYSSEY_LOAD_FACTORS from the Honda carcontroller. The module imports the params library, which a tree
  that was never built doesn't have, so fall back to reading the constant from the source (never executed)."""
  try:
    from opendbc.car.honda.carcontroller import ODYSSEY_LOAD_FACTORS
    return tuple(float(f) for f in ODYSSEY_LOAD_FACTORS)
  except (ImportError, OSError):
    pass
  spec = importlib.util.find_spec("opendbc")
  if spec is None or not spec.submodule_search_locations:
    raise RuntimeError("opendbc is not importable: can't read ODYSSEY_LOAD_FACTORS")
  src = Path(next(iter(spec.submodule_search_locations))) / "car" / "honda" / "carcontroller.py"
  for node in ast.parse(src.read_text(encoding="utf-8")).body:
    if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "ODYSSEY_LOAD_FACTORS" for t in node.targets):
      return tuple(float(f) for f in ast.literal_eval(node.value))
  raise RuntimeError(f"ODYSSEY_LOAD_FACTORS not found in {src}")


def parse_preset(entries):
  """OdysseyLoadPreset from initData.params entries (objects with .key and .value, or (key, value) pairs).
  The value is the param's text as bytes, e.g. b"1". None if the key is missing or isn't a number."""
  for e in entries:
    key, value = (e.key, e.value) if hasattr(e, "key") else e
    if (key.decode() if isinstance(key, bytes) else key) != PRESET_PARAM:
      continue
    try:
      return int(bytes(value).decode().strip())
    except (ValueError, UnicodeDecodeError):
      return None
  return None


def nearest_preset(c_gas, factors, empty_c_gas=EMPTY_C_GAS):
  """Index of the preset whose factor is closest to the load the gas response implies. A van that is m times
  heavier gets 1/m of the acceleration per gas count (odyssey_load_sim.py), so implied load = empty c_gas / c_gas."""
  if not np.isfinite(c_gas) or c_gas <= 0:
    return None
  implied = empty_c_gas / c_gas
  return int(np.argmin([abs(implied - f) for f in factors]))


def estimate(d, factors, min_samples=MIN_SAMPLES, delay_s=DELAY_S):
  """Fit the plant to rows from fit_plant.load() and say what load it looks like. Pure: no I/O.
  Returns a dict; 'nearest' is None when there are too few samples (or no usable c_gas)."""
  out = {"n": 0, "rmse": float("nan"), "c_gas": float("nan"), "b": float("nan"), "rel": float("nan"), "implied": float("nan"),
         "nearest": None}
  if d.ndim != 2 or len(d) < 2:
    return out
  dt = float(np.median(np.diff(d[:, 0])))
  if not dt > 0:
    return out
  try:
    coef, rmse, n = fit_plant.fit(d, dt, delay_s)
  except (ValueError, np.linalg.LinAlgError):
    return out
  out["n"], out["rmse"] = int(n), float(rmse)
  if n == 0:
    return out
  out["c_gas"], out["b"] = float(coef[0]), float(coef[3])
  out["rel"] = out["c_gas"] / EMPTY_C_GAS
  out["implied"] = EMPTY_C_GAS / out["c_gas"] if out["c_gas"] > 0 else float("nan")
  if n >= min_samples:
    out["nearest"] = nearest_preset(out["c_gas"], factors)
  return out


def format_line(route, preset, est, factors, min_samples=MIN_SAMPLES):
  logged = "?" if preset is None else str(preset)
  head = f"{os.path.basename(route)}: preset {logged}"
  if est["n"] == 0 or not np.isfinite(est["c_gas"]):
    return f"{head} | n=0, no usable samples | no suggestion"
  fit_txt = (f"n={est['n']} rmse {est['rmse']:.3f} | c_gas {est['c_gas'] * 1000:.3f}/1000cnt ({est['rel']:.2f}x empty, " +
             f"implied load {est['implied']:.2f}) b {est['b']:.2f}")
  if est["nearest"] is None:
    why = f"fewer than {min_samples} samples" if est["n"] < min_samples else "c_gas not positive"
    return f"{head} | {fit_txt} | no suggestion ({why})"
  i = est["nearest"]
  note = ""
  if preset is not None and preset != i:
    note = " (differs from logged)"
  return f"{head} | {fit_txt} | nearest preset {i} (factor {factors[i]:.2f}){note}"


def route_files(prefix):
  return sorted(glob.glob(f"{prefix}--*/rlog.zst"))


def read_preset(files):
  """Preset at the start of the route: the first initData in the first segment. A change mid-drive isn't visible."""
  if not files:
    return None
  from openpilot.tools.lib.logreader import LogReader
  for m in LogReader(files[0]):
    if m.which() == "initData":
      return parse_preset(m.initData.params.entries)
  return None


def main(argv):
  args = list(argv)
  min_samples = MIN_SAMPLES
  if "--min-samples" in args:
    i = args.index("--min-samples")
    min_samples = int(args[i + 1])
    del args[i:i + 2]
  if not args:
    sys.exit("usage: load_estimate.py <route prefix> [...] [--min-samples N]")
  factors = load_factors()
  for prefix in args:
    files = route_files(prefix)
    if not files:
      print(f"{os.path.basename(prefix)}: no segments found")
      continue
    est = estimate(fit_plant.load(files), factors, min_samples)
    print(format_line(prefix, read_preset(files), est, factors, min_samples))


if __name__ == "__main__":
  main(sys.argv[1:])
