# How often does steering hit the Odyssey caps (2560 normal, 3840 opened), by speed band, and how far off the
# planned curve is the van while capped? Do steering faults (carState.steerFaultTemporary / steerFaultPermanent)
# start right after the command sat at the cap? Only routes logged by our builds (carOutput.actuatorsOutput.torqueOutputCan).
# All times come from the row timestamps, never from counting frames.
# usage: steer_cap_report.py <route prefix> [<route prefix> ...]
import glob
import sys
import typing
from concurrent.futures import ProcessPoolExecutor
from statistics import median

import numpy as np

CAP_LKA, CAP_MAX = 2560, 3840
CAP_WINDOW = 15  # "at the cap" is within this many counts of CAP_LKA; "opened" is more than this above it
BANDS = [(0, 34, "<34 mph"), (34, 55, "34-55"), (55, 74, "55-74"), (74, 200, ">74 mph")]
GAP = 0.05  # a row counts the time to the next row, at most this: a hole in the log (segment gap, hands on) is not steering time
FAULT_LOOKBACK = 1.0  # a fault is "after the cap" when the command was at or above CAP_LKA within this many seconds before it


class Row(typing.NamedTuple):
  t: float  # logMonoTime, s
  mph: float
  torque: float  # abs(torqueOutputCan)
  err: float  # (desiredCurvature - curvature) * v^2, m/s^2
  temp: bool  # carState.steerFaultTemporary
  perm: bool  # carState.steerFaultPermanent


def read_seg(fn):
  from openpilot.tools.lib.logreader import LogReader  # lazy: summarize() is testable without the log tooling

  out = []
  v, lat, pressed, desired, actual, temp, perm = 0.0, False, False, 0.0, 0.0, False, False
  try:
    for m in LogReader(fn):
      w = m.which()
      if w == "carState":
        v, pressed = m.carState.vEgo, m.carState.steeringPressed
        temp, perm = m.carState.steerFaultTemporary, m.carState.steerFaultPermanent
      elif w == "carControl":
        lat = m.carControl.latActive
      elif w == "controlsState":
        desired, actual = m.controlsState.desiredCurvature, m.controlsState.curvature
      elif w == "carOutput" and lat and not pressed:
        out.append(Row(m.logMonoTime * 1e-9, v * 2.237, abs(m.carOutput.actuatorsOutput.torqueOutputCan),
                       (desired - actual) * v * v, bool(temp), bool(perm)))
  except Exception as e:
    print(f"  ! {fn}: {type(e).__name__}"[:120])
  return out


def durations(rows, gap=GAP):
  """Seconds each row stands for: the time to the next row, at most gap. The last row counts 0 (nothing follows it)."""
  return [min(max(rows[i + 1].t - r.t, 0.0), gap) if i + 1 < len(rows) else 0.0 for i, r in enumerate(rows)]


def _band(mph):
  return next((name for lo, hi, name in BANDS if lo <= mph < hi), BANDS[-1][2])


def fault_episodes(rows, flag, gap=GAP):
  """Episodes of one fault flag ('temp' or 'perm'): runs of consecutive flagged rows with no step over gap.
  Each is {"band", "start", "seconds", "after_cap"}; after_cap: the command was >= CAP_LKA in the FAULT_LOOKBACK s up to the start."""
  dts = durations(rows, gap)
  out = []
  prev = None  # index of the last flagged row of the open episode
  for i, r in enumerate(rows):
    if not getattr(r, flag):
      prev = None
      continue
    if prev is None or r.t - rows[prev].t > gap:
      j = i
      while j > 0 and r.t - rows[j - 1].t <= FAULT_LOOKBACK:
        j -= 1
      out.append({"band": _band(r.mph), "start": r.t, "seconds": 0.0,
                  "after_cap": any(x.torque >= CAP_LKA for x in rows[j:i + 1])})
    out[-1]["seconds"] += dts[i]
    prev = i
  return out


def summarize(rows):
  """Per speed band: seconds, seconds at the 2560 cap (within CAP_WINDOW), seconds opened past it, the lateral error
  while at the cap, and the temporary and permanent steer-fault episodes (count, seconds, how many after the cap)."""
  rows = list(rows)
  dts = durations(rows)
  stats = {name: {"s": 0.0, "at_cap_s": 0.0, "above_s": 0.0, "errs": []} for _, _, name in BANDS}
  for r, d in zip(rows, dts, strict=True):
    s = stats[_band(r.mph)]
    s["s"] += d
    if CAP_LKA - CAP_WINDOW <= r.torque <= CAP_LKA + CAP_WINDOW:
      s["at_cap_s"] += d
      s["errs"].append(abs(r.err))
    if r.torque > CAP_LKA + CAP_WINDOW:
      s["above_s"] += d
  eps = {flag: fault_episodes(rows, flag) for flag in ("temp", "perm")}
  bands = {}
  for _, _, name in BANDS:
    s = stats[name]
    bands[name] = {"seconds": s["s"], "at_cap_s": s["at_cap_s"], "above_s": s["above_s"],
                   "err_median": median(s["errs"]) if s["errs"] else None, "err_max": max(s["errs"]) if s["errs"] else None}
    for flag, flag_eps in eps.items():
      mine = [e for e in flag_eps if e["band"] == name]
      bands[name][flag] = {"episodes": len(mine), "seconds": sum(e["seconds"] for e in mine),
                           "after_cap": sum(e["after_cap"] for e in mine)}
  return {"seconds": sum(dts), "bands": bands}


def format_report(summary):
  lines = []
  for name, b in summary["bands"].items():
    if not b["seconds"] and not b["temp"]["episodes"] and not b["perm"]["episodes"]:
      continue
    e = f"| lateral error while capped median {b['err_median']:.2f}, max {b['err_max']:.2f} m/s^2" if b["err_median"] is not None else ""
    pct = 100 * b["at_cap_s"] / b["seconds"] if b["seconds"] else 0.0
    lines.append(f"  {name:8s} {b['seconds'] / 60:6.1f} min | at 2560 cap {b['at_cap_s']:6.1f} s ({pct:.2f}%) | " +
                 f"opened past 2560 {b['above_s']:5.1f} s {e}")
    f = ", ".join(f"{label} {b[k]['episodes']} ep {b[k]['seconds']:.1f} s ({b[k]['after_cap']} after the 2560 cap)"
                  for k, label in (("temp", "temporary"), ("perm", "permanent")))
    lines.append(f"           steer faults: {f}")
  return lines


def main():
  files = [f for p in sys.argv[1:] for f in glob.glob(f"{p}--*/rlog.zst")]
  with ProcessPoolExecutor() as ex:
    rows = [r for seg in ex.map(read_seg, files) for r in seg]
  rows.sort(key=lambda r: r.t)  # glob order is arbitrary and the time steps need neighbours in time order
  summary = summarize(rows)
  print(f"steering time (engaged, hands off): {len(rows)} frames, {summary['seconds'] / 60:.0f} min")
  if not rows:
    return
  t = np.array([r.torque for r in rows])
  print(f"max command {t.max():.0f} | p99 {np.percentile(t, 99):.0f} | p99.9 {np.percentile(t, 99.9):.0f}")
  for line in format_report(summary):
    print(line)


if __name__ == "__main__":
  main()
