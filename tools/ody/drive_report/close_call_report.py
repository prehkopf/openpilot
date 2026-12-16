# How often does the van get close to a lead, and what happens? Close call = a lead is present, closing (vRel < 0), vEgo > 2 m/s and
# time to collision dRel / -vRel < 3 s. Per close call: when, how long, min TTC and gap, whether openpilot long was active, how hard it
# asked to brake and how soon, how hard the van braked, when the driver first touched the brake, and whether FCW fired.
# Then totals per speed band. Report only: it sizes the stock collision braking that openpilot longitudinal turns off, it changes nothing.
# usage: close_call_report.py <route prefix> [<route prefix> ...]
import glob
import os
import re
import sys
import typing
from concurrent.futures import ProcessPoolExecutor

DT = 0.05  # radarState runs at 20 Hz; one row = one radarState message
MPH = 2.237
BANDS = [(0, 34, "<34 mph"), (34, 55, "34-55"), (55, 200, ">55 mph")]
TTC_MAX = 3.0  # s, a close call needs a time to collision below this
V_MIN = 2.0  # m/s, and an ego speed above this
GAP = 0.2  # a time step larger than this between rows of one route ends an episode (and a row counts at most this long)
MERGE_GAP_S = 0.3  # non-qualifying rows (radar vRel noise, a TTC blip) shorter than this do not split an episode in two

class Row(typing.NamedTuple):
  route: str
  t: float
  lead: bool  # radarState.leadOne.present
  d_rel: float
  v_rel: float
  v_ego: float
  a_ego: float
  brake: bool  # driver brake pedal
  long_active: bool
  a_cmd: float  # carControl actuators.accel
  a_target: float  # longitudinalPlan.aTarget
  fcw: bool  # longitudinalPlan.fcw or an fcw onroad event


def read_seg(fn, route):
  from openpilot.tools.lib.logreader import LogReader

  out = []
  v, a, brake, long_active, a_cmd, a_target, plan_fcw, event_fcw = 0.0, 0.0, False, False, 0.0, 0.0, False, False
  seen_car = False
  try:
    for m in LogReader(fn):
      w = m.which()
      if w == "carState":
        v, a, brake = m.carState.vEgo, m.carState.aEgo, m.carState.brakePressed
        seen_car = True
      elif w == "carControl":
        long_active, a_cmd = m.carControl.longActive, m.carControl.actuators.accel
      elif w == "longitudinalPlan":
        a_target, plan_fcw = m.longitudinalPlan.aTarget, m.longitudinalPlan.fcw
      elif w == "onroadEvents":
        event_fcw = any(str(e.name) == "fcw" for e in m.onroadEvents)  # sent about once a second and when the events change
      elif w == "radarState" and seen_car:
        lo = m.radarState.leadOne
        out.append(Row(route, m.logMonoTime * 1e-9, lo.present, lo.dRel, lo.vRel, v, a, brake, long_active, a_cmd, a_target,
                       plan_fcw or event_fcw))
  except Exception as e:
    print(f"  ! {fn}: {type(e).__name__}"[:120])
  return out


def band_of(v_ego):
  mph = v_ego * MPH
  return next((name for lo, hi, name in BANDS if lo <= mph < hi), BANDS[-1][2])


def is_close(r):
  return r.lead and r.v_rel < 0 and r.v_ego > V_MIN and r.d_rel / -r.v_rel < TTC_MAX


def dwells(rows):
  # seconds each row stands for: the time to the next row of the same route, at most GAP; the last row of a route counts DT
  nexts = [*rows[1:], None][:len(rows)]
  return [DT if nxt is None or nxt.route != r.route else min(nxt.t - r.t, GAP) for r, nxt in zip(rows, nexts, strict=True)]


def summarize(rows):
  bands = {name: {"minutes": 0.0, "long_minutes": 0.0, "episodes": 0, "seconds": 0.0, "min_ttc": None, "long_active": 0, "fcw": 0, "braked": 0}
           for _, _, name in BANDS}
  first_t = {}
  for r, dwell in zip(rows, dwells(rows), strict=True):
    first_t.setdefault(r.route, r.t)
    b = bands[band_of(r.v_ego)]
    b["minutes"] += dwell / 60
    if r.long_active:
      b["long_minutes"] += dwell / 60

  episodes = []
  cur = []

  def close():
    if not cur:
      return
    start = cur[0]
    worst = min(cur, key=lambda r: r.a_cmd)  # first row with the most negative accel request
    brake = next((r for r in cur if r.brake), None)
    ep = {"route": start.route, "start_min": (start.t - first_t[start.route]) / 60, "duration_s": cur[-1].t - start.t,
          "min_ttc": min(r.d_rel / -r.v_rel for r in cur), "min_d_rel": min(r.d_rel for r in cur), "mph": start.v_ego * MPH,
          "long_active": start.long_active, "min_a_cmd": worst.a_cmd, "a_cmd_after_s": worst.t - start.t,
          "min_a_target": min(r.a_target for r in cur), "min_a_ego": min(r.a_ego for r in cur),
          "brake_after_s": None if brake is None else brake.t - start.t, "fcw": any(r.fcw for r in cur)}
    episodes.append(ep)
    b = bands[band_of(start.v_ego)]
    b["episodes"] += 1
    b["seconds"] += ep["duration_s"]
    b["min_ttc"] = ep["min_ttc"] if b["min_ttc"] is None else min(b["min_ttc"], ep["min_ttc"])
    b["long_active"] += ep["long_active"]
    b["fcw"] += ep["fcw"]
    b["braked"] += brake is not None
    cur.clear()

  # cur holds only qualifying rows, so the episode's stats, end time and duration come from its last qualifying row. Rows that do not
  # qualify are skipped over as long as the next qualifying row follows within MERGE_GAP_S, on the same route, with no time step above GAP.
  prev = None
  for r in rows:
    if prev is not None and (r.route != prev.route or r.t - prev.t > GAP):
      close()
    if is_close(r):
      if cur and r.t - cur[-1].t > MERGE_GAP_S:
        close()
      cur.append(r)
    prev = r
  close()
  return {"bands": bands, "episodes": episodes}


def format_report(summary):
  yn = {True: "yes", False: "no"}
  lines = []
  for name, b in summary["bands"].items():
    ttc = "-" if b["min_ttc"] is None else f"{b['min_ttc']:.2f} s"
    lines.append(f"  {name:8s} {b['minutes']:6.1f} min ({b['long_minutes']:.1f} with op long) | close calls {b['episodes']} for {b['seconds']:.1f} s | " +
                 f"min TTC {ttc} | op long active {b['long_active']} | FCW {b['fcw']} | driver braked {b['braked']}")
  eps = summary["episodes"]
  lines.append(f"close calls (TTC < {TTC_MAX:g} s): {len(eps)}")
  for e in eps:
    brake = "none" if e["brake_after_s"] is None else f"{e['brake_after_s']:.1f} s"
    lines.append(f"  {e['route']} {e['start_min']:.1f} min | {e['duration_s']:.1f} s | {e['mph']:.0f} mph | min TTC {e['min_ttc']:.2f} s | " +
                 f"min gap {e['min_d_rel']:.1f} m | op long {yn[e['long_active']]} | asked {e['min_a_cmd']:.2f} after {e['a_cmd_after_s']:.1f} s | " +
                 f"plan {e['min_a_target']:.2f} | got {e['min_a_ego']:.2f} | driver brake {brake} | FCW {yn[e['fcw']]}")
  return lines


def main():
  rows = []
  for prefix in sys.argv[1:]:
    route = os.path.basename(prefix.rstrip("/\\"))
    files = sorted(glob.glob(f"{prefix}--*/rlog.zst"), key=lambda f: int(re.search(r"--(\d+)[\\/]rlog\.zst$", f).group(1)))
    with ProcessPoolExecutor() as ex:
      for seg in ex.map(read_seg, files, [route] * len(files)):
        rows.extend(seg)
  print(f"radarState frames: {len(rows)} ({len(rows) * DT / 60:.0f} min)")
  if not rows:
    return
  for line in format_report(summarize(rows)):
    print(line)


if __name__ == "__main__":
  main()
