#!/usr/bin/env python3
# Fit a longitudinal response model of the van from recorded drives (Odyssey gas units, 0..1600 counts):
#   aEgo(t + d) = c_gas * gas(t) + c0 + c_v2 * v^2 - b * g * sin(pitch)
# over engaged, pedal-free gas samples, and pick the delay d with the lowest error.
# usage: fit_plant.py <segment dir> [...]   e.g. fit_plant.py ~/rlogs/00000007--* ~/rlogs/00000008--*
# The empty-van fit from routes 7 and 8 is the plant in opendbc/car/honda/tests/odyssey_load_sim.py.
# Fit a loaded drive the same way and compare c_gas and b to calibrate the van-load presets.
import os
import sys
import numpy as np

G = 9.81
MIN_SAMPLES = 100


def segment_key(path):
  path = os.path.normpath(path)
  folder = os.path.dirname(path) if os.path.basename(path) == "rlog.zst" else path
  route, sep, segment = folder.rpartition("--")
  if sep and segment.isdecimal():
    return route, int(segment)
  return path, -1


def load(paths):
  from openpilot.tools.lib.logreader import LogReader
  rows = []  # t, gas, aEgo, v, pitch, longActive, gasPressed, brakePressed
  for p in paths:
    fn = os.path.join(p, "rlog.zst") if os.path.isdir(p) else p
    cs = cc = None
    for m in LogReader(fn):
      w = m.which()
      if w == "carState":
        cs = m.carState
      elif w == "carControl":
        cc = m.carControl
      elif w == "carOutput" and cs is not None and cc is not None:
        pitch = cc.orientationNED[1] if len(cc.orientationNED) == 3 else float("nan")
        rows.append((m.logMonoTime * 1e-9, m.carOutput.actuatorsOutput.gas, cs.aEgo, cs.vEgo, pitch,
                     cc.longActive, cs.gasPressed, cs.brakePressed))
  return np.array(rows, dtype=float).reshape(-1, 8)


def fit(d, dt, delay_s):
  t, gas, aego, v, pitch, act, gp, bp = d.T
  k = int(round(delay_s / dt))
  idx = np.arange(len(d) - k)
  ok = ((act[idx] > 0) & (gp[idx] == 0) & (bp[idx] == 0) & (gas[idx] > 0) & np.isfinite(pitch[idx]) &
        (v[idx] > 3) & (np.abs(t[idx + k] - t[idx] - delay_s) < 0.05))
  i = idx[ok]
  if not len(i):
    return np.zeros(4), float("nan"), 0
  X = np.column_stack([gas[i], np.ones(len(i)), v[i] ** 2, -G * np.sin(pitch[i])])
  y = aego[i + k]
  coef, *_ = np.linalg.lstsq(X, y, rcond=None)
  return coef, np.sqrt(np.mean((y - X @ coef) ** 2)), len(i)


def main(paths):
  if not paths:
    sys.exit("usage: fit_plant.py <segment dir or rlog.zst> [...]")
  d = load(sorted(paths, key=segment_key))
  if len(d) < MIN_SAMPLES:
    sys.exit("no engaged, pedal-free gas samples (need at least 100)")
  print(f"{len(paths)} segments, {len(d)} samples, {d[:, 5].mean() * 100:.0f}% longActive")
  dt = np.median(np.diff(d[:, 0]))
  if not np.isfinite(dt) or dt <= 0:
    sys.exit("no engaged, pedal-free gas samples (invalid sample interval)")
  best = None
  for delay in np.arange(0.2, 1.21, 0.1):
    coef, rmse, n = fit(d, dt, delay)
    print(f"delay {delay:.1f}s: rmse {rmse:.3f}  n={n}  c_gas={coef[0] * 1000:.3f}/1000cnt c0={coef[1]:.3f} " +
          f"c_v2={coef[2] * 1000:.4f}e-3 b={coef[3]:.2f}")
    if n >= MIN_SAMPLES and np.isfinite(rmse) and (best is None or rmse < best[1]):
      best = (delay, rmse, coef, n)
  if best is None:
    sys.exit("no engaged, pedal-free gas samples (need at least 100)")
  delay, rmse, coef, n = best
  print(f"BEST delay {delay:.1f}s rmse {rmse:.3f} n={n}")
  print("PLANT", ",".join(f"{x:.6g}" for x in (delay, *coef)))


if __name__ == "__main__":
  main(sys.argv[1:])
