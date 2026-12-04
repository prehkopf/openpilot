# How does Dynamic Experimental Control (DEC) behave on recorded drives? Per speed band: minutes with DEC active under
# openpilot long, share of that time in blended mode, blended seconds by reason, and how often the model set the accel.
# Then every blended episode at or above 55 mph: when, how long, why, lead car, min aTarget, driver pedal within 3 s after.
# usage: dec_report.py <route prefix> [<route prefix> ...]
import glob
import os
import re
import sys
import typing
from concurrent.futures import ProcessPoolExecutor

DT = 0.05  # longitudinalPlan runs at 20 Hz; one row = one longitudinalPlan message
MPH = 2.237
BANDS = [(0, 34, "<34 mph"), (34, 55, "34-55"), (55, 200, ">55 mph")]
HIGH = ">55 mph"
PEDAL_WINDOW = 3.0
GAP = 0.2  # a time step larger than this between rows of one route ends an episode

Row = typing.NamedTuple("Row", [("route", str), ("t", float), ("mph", float), ("gas", bool), ("brake", bool),
                                ("long_active", bool), ("exp", bool), ("dec_enabled", bool), ("dec_active", bool),
                                ("state", str), ("reason", str), ("source", str), ("a_target", float), ("lead", bool)])


def read_seg(fn, route):
  from openpilot.tools.lib.logreader import LogReader

  out = []
  v, gas, brake, exp, long_active, lead = 0.0, False, False, False, False, False
  dec_enabled, dec_active, state, reason = False, False, "acc", "none"
  seen_car = False
  try:
    for m in LogReader(fn):
      w = m.which()
      if w == "carState":
        v, gas, brake = m.carState.vEgo, m.carState.gasPressed, m.carState.brakePressed
        seen_car = True
      elif w == "selfdriveState":
        exp = m.selfdriveState.experimentalMode
      elif w == "carControl":
        long_active = m.carControl.longActive
      elif w == "longitudinalPlanSP":
        dec = m.longitudinalPlanSP.dec
        dec_enabled, dec_active, state, reason = dec.enabled, dec.active, str(dec.state), str(dec.reason)
      elif w == "radarState":
        lead = m.radarState.leadOne.present
      elif w == "longitudinalPlan" and seen_car:
        lp = m.longitudinalPlan
        out.append(Row(route, m.logMonoTime * 1e-9, v * MPH, gas, brake, long_active, exp, dec_enabled, dec_active,
                       state, reason, str(lp.longitudinalPlanSource), lp.aTarget, lead))
  except Exception as e:
    print(f"  ! {fn}: {type(e).__name__}"[:120])
  return out


def _reason(r):
  return r.reason if r.reason else "none"


def summarize(rows):
  stats = {name: {"n": 0, "blended": 0, "e2e": 0, "by_reason": {}} for _, _, name in BANDS}
  for r in rows:
    if not (r.long_active and r.exp and r.dec_enabled and r.dec_active):
      continue
    band = next((name for lo, hi, name in BANDS if lo <= r.mph < hi), BANDS[-1][2])
    s = stats[band]
    s["n"] += 1
    if r.state == "blended":
      s["blended"] += 1
      s["e2e"] += r.source == "e2e"
      rs = _reason(r)
      s["by_reason"][rs] = s["by_reason"].get(rs, 0) + 1
  bands = {}
  for _, _, name in BANDS:
    s = stats[name]
    bands[name] = {
      "active_min": s["n"] * DT / 60,
      "blended_share": s["blended"] / s["n"] if s["n"] else 0.0,
      "blended_s_by_reason": {k: n * DT for k, n in s["by_reason"].items()},
      "e2e_share": s["e2e"] / s["blended"] if s["blended"] else 0.0,
    }

  first_t = {}
  for r in rows:
    first_t.setdefault(r.route, r.t)

  def is_high_blended(r):
    return r.long_active and r.exp and r.dec_enabled and r.dec_active and r.state == "blended" and r.mph >= 55

  episodes = []
  cur = []

  def close():
    if not cur:
      return
    route = cur[0].route
    end = cur[-1].t
    reasons = []
    for r in cur:
      if _reason(r) not in reasons:
        reasons.append(_reason(r))
    pedal = any(x.route == route and cur[0].t <= x.t <= end + PEDAL_WINDOW and (x.gas or x.brake) for x in rows)
    episodes.append({"route": route, "start_min": (cur[0].t - first_t[route]) / 60, "duration_s": len(cur) * DT,
                     "reasons": reasons, "lead": any(x.lead for x in cur), "min_a_target": min(x.a_target for x in cur),
                     "pedal": pedal})
    cur.clear()

  for r in rows:
    if cur and (r.route != cur[-1].route or r.t - cur[-1].t > GAP):
      close()
    if is_high_blended(r):
      cur.append(r)
    else:
      close()
  close()
  return {"bands": bands, "episodes": episodes}


def format_report(summary):
  yn = {True: "yes", False: "no"}
  lines = []
  for name, b in summary["bands"].items():
    reasons = ", ".join(f"{k} {v:.1f} s" for k, v in b["blended_s_by_reason"].items()) or "-"
    lines.append(f"  {name:8s} {b['active_min']:6.1f} min DEC active | blended {100 * b['blended_share']:.1f}% | " +
                 f"by reason {reasons} | model set accel {100 * b['e2e_share']:.0f}% of blended")
  eps = summary["episodes"]
  lines.append(f"blended episodes >= 55 mph: {len(eps)}")
  for e in eps:
    lines.append(f"  {e['route']} {e['start_min']:.1f} min | {e['duration_s']:.1f} s | {'+'.join(e['reasons'])} | " +
                 f"lead {yn[e['lead']]} | min aTarget {e['min_a_target']:.2f} | pedal within 3 s {yn[e['pedal']]}")
  return lines


def main():
  rows = []
  for prefix in sys.argv[1:]:
    route = os.path.basename(prefix.rstrip("/\\"))
    files = sorted(glob.glob(f"{prefix}--*/rlog.zst"), key=lambda f: int(re.search(r"--(\d+)[\\/]rlog\.zst$", f).group(1)))
    with ProcessPoolExecutor() as ex:
      for seg in ex.map(read_seg, files, [route] * len(files)):
        rows.extend(seg)
  print(f"longitudinalPlan frames: {len(rows)} ({len(rows) * DT / 60:.0f} min)")
  if not rows:
    return
  for line in format_report(summarize(rows)):
    print(line)


if __name__ == "__main__":
  main()
