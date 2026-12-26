# How does Dynamic Experimental Control (DEC) behave on recorded drives? Per speed band: minutes with DEC active under
# openpilot long, share of that time in blended mode, blended seconds by reason, and how often the model set the accel.
# Then every blended episode at or above 55 mph: when, how long, why, lead car, min aTarget, driver pedal within 3 s after.
# Durations use row timestamps. The highway-rule section compares time that would move to ACC with time that stays blended.
# usage: dec_report.py <route prefix> [<route prefix> ...]
import glob
import os
import re
import sys
import typing
from concurrent.futures import ProcessPoolExecutor

DT = 0.05  # nominal longitudinalPlan frame at 20 Hz
MPH = 2.237
BANDS = [(0, 34, "<34 mph"), (34, 55, "34-55"), (55, 200, ">55 mph")]
HIGH = ">55 mph"
PEDAL_WINDOW = 3.0
GAP = 0.2  # a time step larger than this between rows of one route ends an episode

class Row(typing.NamedTuple):
  route: str
  t: float
  mph: float
  gas: bool
  brake: bool
  long_active: bool
  exp: bool
  dec_enabled: bool
  dec_active: bool
  state: str
  reason: str
  source: str
  a_target: float
  lead: bool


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


def row_durations(rows):
  # Seconds each row stands for: the time to the next row of the same route (rows in time order per route).
  # A gap larger than GAP, or the route's last row, counts one nominal frame (DT); a doubled frame counts 0.
  out = [DT] * len(rows)
  prev = {}
  for i, r in enumerate(rows):
    j = prev.get(r.route)
    if j is not None:
      dt = r.t - rows[j].t
      if dt <= GAP:
        out[j] = max(dt, 0.0)
    prev[r.route] = i
  return out


def _pedal_after(rows, route, start, end):
  return any(x.route == route and start <= x.t <= end + PEDAL_WINDOW and (x.gas or x.brake) for x in rows)


def _episodes(rows, pred):
  episodes = []
  cur = []
  for i, r in enumerate(rows):
    if cur and (r.route != rows[cur[-1]].route or r.t - rows[cur[-1]].t > GAP):
      episodes.append(cur)
      cur = []
    if pred(r):
      cur.append(i)
    elif cur:
      episodes.append(cur)
      cur = []
  if cur:
    episodes.append(cur)
  return episodes


def _active(r):
  return r.long_active and r.exp and r.dec_enabled and r.dec_active


def _high_blended(r, min_mph=55):
  return _active(r) and r.state == "blended" and r.mph >= min_mph


def highway_rule(rows, min_mph=55, keep=("stopAhead", "stopped", "collision")):
  keep_set = set(keep) | {"collision"}
  to_acc = {"s_by_reason": {}, "episodes": 0, "with_lead": 0, "with_pedal": 0}
  stay_blended = {"s_by_reason": {}, "episodes": 0}
  for r, duration in zip(rows, row_durations(rows), strict=True):
    if _high_blended(r, min_mph):
      reason = _reason(r)
      seconds = (stay_blended if reason in keep_set else to_acc)["s_by_reason"]
      seconds[reason] = seconds.get(reason, 0.0) + duration

  to_acc_episodes = _episodes(rows, lambda r: _high_blended(r, min_mph) and _reason(r) not in keep_set)
  to_acc["episodes"] = len(to_acc_episodes)
  for indices in to_acc_episodes:
    first, last = rows[indices[0]], rows[indices[-1]]
    to_acc["with_lead"] += any(rows[i].lead for i in indices)
    to_acc["with_pedal"] += _pedal_after(rows, first.route, first.t, last.t)
  stay_blended["episodes"] = len(_episodes(rows, lambda r: _high_blended(r, min_mph) and _reason(r) in keep_set))
  return {"min_mph": min_mph, "keep": sorted(keep_set), "to_acc": to_acc, "stay_blended": stay_blended}


def summarize(rows):
  durs = row_durations(rows)
  stats = {name: {"active_s": 0.0, "blended_s": 0.0, "e2e_s": 0.0, "by_reason": {}} for _, _, name in BANDS}
  for r, duration in zip(rows, durs, strict=True):
    if not _active(r):
      continue
    band = next((name for lo, hi, name in BANDS if lo <= r.mph < hi), BANDS[-1][2])
    s = stats[band]
    s["active_s"] += duration
    if r.state == "blended":
      s["blended_s"] += duration
      if r.source == "e2e":
        s["e2e_s"] += duration
      rs = _reason(r)
      s["by_reason"][rs] = s["by_reason"].get(rs, 0.0) + duration
  bands = {}
  for _, _, name in BANDS:
    s = stats[name]
    bands[name] = {
      "active_min": s["active_s"] / 60,
      "blended_share": s["blended_s"] / s["active_s"] if s["active_s"] else 0.0,
      "blended_s_by_reason": s["by_reason"],
      "e2e_share": s["e2e_s"] / s["blended_s"] if s["blended_s"] else 0.0,
    }

  first_t = {}
  for r in rows:
    first_t.setdefault(r.route, r.t)

  episodes = []
  for indices in _episodes(rows, _high_blended):
    first, last = rows[indices[0]], rows[indices[-1]]
    reasons = list(dict.fromkeys(_reason(rows[i]) for i in indices))
    episodes.append({"route": first.route, "start_min": (first.t - first_t[first.route]) / 60,
                     "duration_s": sum(durs[i] for i in indices), "reasons": reasons,
                     "lead": any(rows[i].lead for i in indices), "min_a_target": min(rows[i].a_target for i in indices),
                     "pedal": _pedal_after(rows, first.route, first.t, last.t)})
  return {"bands": bands, "episodes": episodes, "highway_rule": highway_rule(rows)}


def _format_reasons(seconds):
  return ", ".join(f"{reason} {duration:.1f} s" for reason, duration in seconds.items()) or "-"


def format_report(summary):
  yn = {True: "yes", False: "no"}
  lines = []
  for name, b in summary["bands"].items():
    reasons = _format_reasons(b["blended_s_by_reason"])
    lines.append(f"  {name:8s} {b['active_min']:6.1f} min DEC active | blended {100 * b['blended_share']:.1f}% | " +
                 f"by reason {reasons} | model set accel {100 * b['e2e_share']:.0f}% of blended")
  eps = summary["episodes"]
  lines.append(f"blended episodes >= 55 mph: {len(eps)}")
  for e in eps:
    lines.append(f"  {e['route']} {e['start_min']:.1f} min | {e['duration_s']:.1f} s | {'+'.join(e['reasons'])} | " +
                 f"lead {yn[e['lead']]} | min aTarget {e['min_a_target']:.2f} | pedal within 3 s {yn[e['pedal']]}")
  if "highway_rule" in summary:
    rule = summary["highway_rule"]
    acc, blended = rule["to_acc"], rule["stay_blended"]
    acc_seconds, blended_seconds = acc["s_by_reason"], blended["s_by_reason"]
    lines.append(f"highway rule (>= {rule['min_mph']} mph: stay in ACC unless {'/'.join(rule['keep'])}):")
    lines.append(f"  would be ACC: {sum(acc_seconds.values()):.1f} s, {acc['episodes']} episodes " +
                 f"(lead {acc['with_lead']}, pedal within 3 s {acc['with_pedal']}) | by reason {_format_reasons(acc_seconds)}")
    lines.append(f"  stays blended: {sum(blended_seconds.values()):.1f} s, {blended['episodes']} episodes " +
                 f"| by reason {_format_reasons(blended_seconds)}")
  return lines


def main():
  rows = []
  for prefix in sys.argv[1:]:
    route = os.path.basename(prefix.rstrip("/\\"))
    files = sorted(glob.glob(f"{prefix}--*/rlog.zst"), key=lambda f: int(re.search(r"--(\d+)[\\/]rlog\.zst$", f).group(1)))
    with ProcessPoolExecutor() as ex:
      for seg in ex.map(read_seg, files, [route] * len(files)):
        rows.extend(seg)
  print(f"longitudinalPlan frames: {len(rows)} ({sum(row_durations(rows)) / 60:.0f} min)")
  if not rows:
    return
  for line in format_report(summarize(rows)):
    print(line)


if __name__ == "__main__":
  main()
