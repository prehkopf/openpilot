"""Pure, numpy-only launch response metrics for launch_eval.py (importable without the openpilot build)."""
import numpy as np


def launch_response(t, v_ego, a_ego, standstill, cmd_accel, t_start, target_v):
  t = np.asarray(t, dtype=float)
  v_ego = np.asarray(v_ego, dtype=float)
  a_ego = np.asarray(a_ego, dtype=float)
  cmd_accel = np.asarray(cmd_accel, dtype=float)
  standstill = np.asarray(standstill, dtype=bool)
  m = t >= t_start
  if not m.any():
    raise ValueError("no samples at or after t_start")
  peak_a = float(a_ego[m].max())
  peak_cmd = float(cmd_accel[m].max())
  a, ts = a_ego[m], t[m]
  if len(a) < 3:
    jerk_p95 = 0.0
  else:
    jerk_p95 = float(np.percentile(np.abs(np.diff(a) / np.maximum(np.diff(ts), 1e-3)), 95))
  t_to_target = None
  k_leave = next((k for k in range(1, len(t)) if standstill[k - 1] and not standstill[k]), None)
  if k_leave is not None:
    k_hit = next((k for k in range(k_leave, len(t)) if v_ego[k] >= target_v), None)
    if k_hit is not None:
      t_to_target = float(t[k_hit] - t[k_leave])
  return {"peak_a": peak_a, "jerk_p95": jerk_p95, "peak_cmd": peak_cmd, "t_to_target": t_to_target}


def summarize(results):
  def med(key):
    vals = [r[key] for r in results if r[key] is not None]
    return float(np.median(vals)) if vals else None
  return {"n": len(results), "peak_a": med("peak_a"), "jerk_p95": med("jerk_p95"), "peak_cmd": med("peak_cmd"),
          "t_to_target": med("t_to_target"), "reached": sum(1 for r in results if r["t_to_target"] is not None)}
