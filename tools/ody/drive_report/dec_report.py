# How does Dynamic Experimental Control (DEC) behave on recorded drives? Per speed band: minutes with DEC active under
# openpilot long, share of that time in blended mode, blended seconds by reason, and how often the model set the accel.
# Then every blended episode at or above 55 mph: when, how long, why, lead car, min aTarget, driver pedal within 3 s after.
# Last, what a "stay in ACC at or above 55 mph unless the model sees a stop" rule would have changed (highway_rule).
# All durations come from the row timestamps (see durations), never from counting messages.
# usage: dec_report.py <route prefix> [<route prefix> ...]
import glob
import os
import re
import sys
import typing
from concurrent.futures import ProcessPoolExecutor

DT = 0.05  # longitudinalPlan runs at 20 Hz; DT is only what the last row of a route counts, durations use timestamps
MPH = 2.237
BANDS = [(0, 34, "<34 mph"), (34, 55, "34-55"), (55, 200, ">55 mph")]
HIGH = ">55 mph"
HIGH_MPH = 55
PEDAL_WINDOW = 3.0
GAP = 0.2  # a time step larger than this between rows of one route ends an episode and counts only GAP of time
KEEP = ("stopAhead", "stopped", "collision")  # DEC reasons where the highway rule leaves DEC blended
ALWAYS_KEEP = "collision"  # never removable: highway_rule adds it to whatever keep is passed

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


def durations(rows):
  """Seconds each row stands for: the time to the next row of the same route, at most GAP, so a dropped frame costs
  what it lasted and a hole in the log costs GAP. The last row of a route counts DT (nothing follows it)."""
  out = []
  for i, r in enumerate(rows):
    nxt = rows[i + 1] if i + 1 < len(rows) else None
    out.append(DT if nxt is None or nxt.route != r.route else min(max(nxt.t - r.t, 0.0), GAP))
  return out


def _counted(r):
  return r.long_active and r.exp and r.dec_enabled and r.dec_active


def _runs(rows, dts, pick, group=lambda r: None):
  """Runs of consecutive picked rows as [(row, seconds), ...]. A run ends at a route change, a step over GAP, a row
  that is not picked, or a change of group(row)."""
  cur = []
  for r, d in zip(rows, dts, strict=True):
    if cur and (not pick(r) or r.route != cur[-1][0].route or r.t - cur[-1][0].t > GAP or group(r) != group(cur[-1][0])):
      yield cur
      cur = []
    if pick(r):
      cur.append((r, d))
  if cur:
    yield cur


def _pedal(rows, route, start, end):
  return any(x.route == route and start <= x.t <= end + PEDAL_WINDOW and (x.gas or x.brake) for x in rows)


def highway_rule(rows, min_mph=HIGH_MPH, keep=KEEP):
  """What 'stay in ACC at or above min_mph unless the model sees a stop' would have changed, on the DEC-active
  blended time at or above min_mph. A row whose reason is in keep stays blended; any other reason would have stayed
  in ACC. 'collision' is always kept, whatever keep says. Episodes are runs of consecutive such rows with the same
  outcome (route, GAP and pedal window as in the episode list). Returns {"min_mph", "keep", "acc", "blended"}, each
  outcome with seconds, episodes and by_reason {reason: {seconds, episodes}} (an episode counts under each of its
  reasons); acc also has with_lead and with_pedal, the episodes with a lead car or a driver pedal within PEDAL_WINDOW."""
  keep = tuple(dict.fromkeys((*keep, ALWAYS_KEEP)))
  out = {"min_mph": min_mph, "keep": keep, "blended": {"seconds": 0.0, "episodes": 0, "by_reason": {}},
         "acc": {"seconds": 0.0, "episodes": 0, "by_reason": {}, "with_lead": 0, "with_pedal": 0}}
  rows = list(rows)
  for run in _runs(rows, durations(rows), lambda r: _counted(r) and r.state == "blended" and r.mph >= min_mph,
                   lambda r: _reason(r) in keep):
    kept = _reason(run[0][0]) in keep
    g = out["blended" if kept else "acc"]
    g["seconds"] += sum(d for _, d in run)
    g["episodes"] += 1
    by = {}
    for r, d in run:
      by[_reason(r)] = by.get(_reason(r), 0.0) + d
    for name, secs in by.items():
      b = g["by_reason"].setdefault(name, {"seconds": 0.0, "episodes": 0})
      b["seconds"] += secs
      b["episodes"] += 1
    if not kept:
      g["with_lead"] += any(r.lead for r, _ in run)
      g["with_pedal"] += _pedal(rows, run[0][0].route, run[0][0].t, run[-1][0].t)
  return out


def summarize(rows):
  rows = list(rows)
  dts = durations(rows)
  stats = {name: {"s": 0.0, "blended": 0.0, "e2e": 0.0, "by_reason": {}} for _, _, name in BANDS}
  for r, d in zip(rows, dts, strict=True):
    if not _counted(r):
      continue
    band = next((name for lo, hi, name in BANDS if lo <= r.mph < hi), BANDS[-1][2])
    s = stats[band]
    s["s"] += d
    if r.state == "blended":
      s["blended"] += d
      if r.source == "e2e":
        s["e2e"] += d
      rs = _reason(r)
      s["by_reason"][rs] = s["by_reason"].get(rs, 0.0) + d
  bands = {}
  for _, _, name in BANDS:
    s = stats[name]
    bands[name] = {
      "active_min": s["s"] / 60,
      "blended_share": s["blended"] / s["s"] if s["s"] else 0.0,
      "blended_s_by_reason": s["by_reason"],
      "e2e_share": s["e2e"] / s["blended"] if s["blended"] else 0.0,
    }

  first_t = {}
  for r in rows:
    first_t.setdefault(r.route, r.t)

  episodes = []
  for run in _runs(rows, dts, lambda r: _counted(r) and r.state == "blended" and r.mph >= HIGH_MPH):
    cur = [r for r, _ in run]
    reasons = []
    for r in cur:
      if _reason(r) not in reasons:
        reasons.append(_reason(r))
    episodes.append({"route": cur[0].route, "start_min": (cur[0].t - first_t[cur[0].route]) / 60,
                     "duration_s": sum(d for _, d in run), "reasons": reasons, "lead": any(x.lead for x in cur),
                     "min_a_target": min(x.a_target for x in cur), "pedal": _pedal(rows, cur[0].route, cur[0].t, cur[-1].t)})
  return {"bands": bands, "episodes": episodes, "rule": highway_rule(rows)}


def _rule_lines(rule):
  def by(g):
    return ", ".join(f"{k} {v['seconds']:.1f} s ({v['episodes']})" for k, v in sorted(g["by_reason"].items())) or "-"
  acc, bl = rule["acc"], rule["blended"]
  return [f"highway rule: stay in ACC at >= {rule['min_mph']} mph unless {'/'.join(rule['keep'])}",
          f"  would stay in ACC: {acc['seconds']:.1f} s in {acc['episodes']} episodes | lead car in {acc['with_lead']}, " +
          f"pedal within {PEDAL_WINDOW:.0f} s in {acc['with_pedal']} | {by(acc)}",
          f"  stays blended:     {bl['seconds']:.1f} s in {bl['episodes']} episodes | {by(bl)}"]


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
  if "rule" in summary:
    lines.extend(_rule_lines(summary["rule"]))
  return lines


def main():
  rows = []
  for prefix in sys.argv[1:]:
    route = os.path.basename(prefix.rstrip("/\\"))
    files = sorted(glob.glob(f"{prefix}--*/rlog.zst"), key=lambda f: int(re.search(r"--(\d+)[\\/]rlog\.zst$", f).group(1)))
    with ProcessPoolExecutor() as ex:
      for seg in ex.map(read_seg, files, [route] * len(files)):
        rows.extend(seg)
  print(f"longitudinalPlan frames: {len(rows)} ({sum(durations(rows)) / 60:.0f} min)")
  if not rows:
    return
  for line in format_report(summarize(rows)):
    print(line)


if __name__ == "__main__":
  main()
