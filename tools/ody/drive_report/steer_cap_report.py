# How often does steering hit the Odyssey caps (2560 normal, 3840 opened), by speed band, and how far off the
# planned curve is the van while capped? Do steering faults (carState.steerFaultTemporary / steerFaultPermanent)
# start right after the command sat at the cap? Only routes logged by our builds (carOutput.actuatorsOutput.torqueOutputCan).
# All times come from the row timestamps, never from counting frames. Each route is read on its own: logMonoTime
# restarts at every boot, so time steps, fault episodes and the "after the cap" lookback never cross a route.
# usage: steer_cap_report.py <route prefix> [<route prefix> ...]
import glob
import re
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
  route: str
  t: float  # logMonoTime, s
  mph: float
  torque: float  # abs(torqueOutputCan)
  err: float  # (desiredCurvature - curvature) * v^2, m/s^2
  temp: bool  # carState.steerFaultTemporary
  perm: bool  # carState.steerFaultPermanent
  eng: bool = True  # engaged and hands off (carControl.latActive and not steeringPressed): only these rows count for the torque statistics


def read_seg(fn, route):
  """Rows of one segment. Every engaged, hands-off carOutput frame gives a row. A frame with a steer fault flag gives a row
  too (eng False when the fault already dropped latActive, see controlsd.py), and so does the frame right after one, so
  the end of a fault is seen."""
  from openpilot.tools.lib.logreader import LogReader  # lazy: summarize() is testable without the log tooling

  out = []
  v, lat, pressed, desired, actual, temp, perm = 0.0, False, False, 0.0, 0.0, False, False
  seen_car, was_fault = False, False
  try:
    for m in LogReader(fn):
      w = m.which()
      if w == "carState":
        v, pressed = m.carState.vEgo, m.carState.steeringPressed
        temp, perm = m.carState.steerFaultTemporary, m.carState.steerFaultPermanent
        seen_car = True
      elif w == "carControl":
        lat = m.carControl.latActive
      elif w == "controlsState":
        desired, actual = m.controlsState.desiredCurvature, m.controlsState.curvature
      elif w == "carOutput" and seen_car:  # before the first carState of a segment the fault flags are unknown
        eng = bool(lat and not pressed)
        fault = bool(temp or perm)
        if eng or fault or was_fault:
          out.append(Row(route, m.logMonoTime * 1e-9, v * 2.237, abs(m.carOutput.actuatorsOutput.torqueOutputCan),
                         (desired - actual) * v * v, bool(temp), bool(perm), eng))
        was_fault = fault
  except Exception as e:
    print(f"  ! {fn}: {type(e).__name__}"[:120])
  return out


def ordered(rows):
  """Routes in the order first seen, each sorted by time. logMonoTime of two routes means nothing against each other."""
  first = {}
  for r in rows:
    first.setdefault(r.route, len(first))
  return sorted(rows, key=lambda r: (first[r.route], r.t))


def durations(rows, gap=GAP):
  """Seconds each row stands for: the time to the next row of the same route, at most gap. The last row of a route counts 0
  (nothing follows it)."""
  out = []
  for i, r in enumerate(rows):
    nxt = rows[i + 1] if i + 1 < len(rows) else None
    out.append(min(max(nxt.t - r.t, 0.0), gap) if nxt is not None and nxt.route == r.route else 0.0)
  return out


def _band(mph):
  return next((name for lo, hi, name in BANDS if lo <= mph < hi), BANDS[-1][2])


def fault_episodes(rows, flag, gap=GAP):
  """Episodes of one fault flag ('temp' or 'perm'): runs of consecutive flagged rows of one route with no step over gap.
  Each is {"band", "start", "seconds", "after_cap"}; after_cap: an engaged row of the same route had the command >= CAP_LKA
  in the FAULT_LOOKBACK s up to the start. Flagged rows count whether or not the engagement was still on."""
  dts = durations(rows, gap)
  out = []
  prev = None  # index of the last flagged row of the open episode
  for i, r in enumerate(rows):
    if not getattr(r, flag):
      prev = None
      continue
    if prev is None or r.route != rows[prev].route or r.t - rows[prev].t > gap:
      j = i
      while j > 0 and rows[j - 1].route == r.route and r.t - rows[j - 1].t <= FAULT_LOOKBACK:
        j -= 1
      out.append({"band": _band(r.mph), "start": r.t, "seconds": 0.0,
                  "after_cap": any(x.eng and x.torque >= CAP_LKA for x in rows[j:i + 1])})
    out[-1]["seconds"] += dts[i]
    prev = i
  return out


def summarize(rows):
  """Per speed band: seconds, seconds at the 2560 cap (within CAP_WINDOW), seconds opened past it, the lateral error
  while at the cap (all from engaged, hands-off rows), and the temporary and permanent steer-fault episodes (count,
  seconds, how many after the cap), which are measured on every row, engaged or not. Rows of different routes are
  never mixed: each route is time-sorted on its own."""
  rows = ordered(rows)
  eng = [r for r in rows if r.eng]
  dts = durations(eng)
  stats = {name: {"s": 0.0, "at_cap_s": 0.0, "above_s": 0.0, "errs": []} for _, _, name in BANDS}
  for r, d in zip(eng, dts, strict=True):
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


def _segment_number(fn):
  m = re.search(r"--(\d+)[\\/]rlog\.zst$", fn)
  return (int(m.group(1)) if m else -1, fn)


def main():
  rows = []
  with ProcessPoolExecutor() as ex:
    for prefix in dict.fromkeys(sys.argv[1:]):
      files = sorted(glob.glob(f"{prefix}--*/rlog.zst"), key=_segment_number)
      for seg in ex.map(read_seg, files, [prefix] * len(files)):
        rows.extend(seg)
  summary = summarize(rows)
  eng = [r for r in rows if r.eng]
  print(f"steering time (engaged, hands off): {len(eng)} frames, {summary['seconds'] / 60:.0f} min")
  if not rows:
    return
  if eng:
    t = np.array([r.torque for r in eng])
    print(f"max command {t.max():.0f} | p99 {np.percentile(t, 99):.0f} | p99.9 {np.percentile(t, 99.9):.0f}")
  for line in format_report(summary):
    print(line)


if __name__ == "__main__":
  main()
