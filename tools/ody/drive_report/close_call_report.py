# Report closing lead-car episodes in recorded rlogs, including commanded and measured acceleration,
# pedal timing and forward collision warnings. Group the episodes by their starting speed.
# usage: close_call_report.py <route prefix> [<route prefix> ...]
import glob
import os
import re
import sys
import typing
from concurrent.futures import ProcessPoolExecutor

MPH = 2.237
BANDS = [(0, 34, "<34 mph"), (34, 55, "34-55"), (55, 200, ">55 mph")]
GAP = 0.2
TTC_MAX = 3.0
MIN_SPEED = 2.0
BRAKE_WINDOW = 3.0


class Row(typing.NamedTuple):
  route: str
  t: float
  lead: bool
  d_rel: float
  v_rel: float
  v_ego: float
  a_ego: float
  brake: bool
  long_active: bool
  accel: float
  a_target: float
  fcw: bool


def read_seg(fn, route):
  from openpilot.tools.lib.logreader import LogReader

  rows = []
  v_ego = a_ego = accel = a_target = 0.0
  seen_car = brake = long_active = lp_fcw = fcw_event = False
  try:
    for msg in LogReader(fn):
      kind = msg.which()
      if kind == "carState":
        car = msg.carState
        v_ego, a_ego, brake = car.vEgo, car.aEgo, car.brakePressed
        seen_car = True
      elif kind == "carControl":
        long_active, accel = msg.carControl.longActive, msg.carControl.actuators.accel
      elif kind == "longitudinalPlan":
        a_target, lp_fcw = msg.longitudinalPlan.aTarget, msg.longitudinalPlan.fcw
      elif kind == "onroadEvents":
        fcw_event = any(str(event.name) == "fcw" for event in msg.onroadEvents)
      elif kind == "radarState" and seen_car:
        lead = msg.radarState.leadOne
        rows.append(Row(route, msg.logMonoTime * 1e-9, lead.present, lead.dRel, lead.vRel,
                        v_ego, a_ego, brake, long_active, accel, a_target, lp_fcw or fcw_event))
  except Exception as exc:
    print(f"  ! {fn}: {type(exc).__name__}"[:120])
  return rows


def ttc(row):
  return row.d_rel / -row.v_rel if row.lead and row.v_rel < 0 else None


def is_close(row):
  time = ttc(row)
  return time is not None and row.v_ego > MIN_SPEED and time < TTC_MAX


def summarize(rows):
  episodes = []
  current = []
  route_rows = {}
  for row in rows:
    route_rows.setdefault(row.route, []).append(row)

  def close():
    if not current:
      return
    first, last = current[0], current[-1]
    same_route = route_rows[first.route]
    command = min((r for r in current if r.long_active), key=lambda r: r.accel, default=None)
    brake = next((r for r in same_route if first.t <= r.t <= last.t + BRAKE_WINDOW and r.brake), None)
    episodes.append({
      "route": first.route,
      "start_min": (first.t - same_route[0].t) / 60,
      "duration_s": last.t - first.t,
      "min_ttc": min(ttc(r) for r in current),
      "min_d_rel": min(r.d_rel for r in current),
      "start_mph": first.v_ego * MPH,
      "long_active": command is not None,
      "min_accel": command.accel if command is not None else None,
      "accel_delay_s": command.t - first.t if command is not None else None,
      "min_a_target": min(r.a_target for r in current),
      "min_a_ego": min(r.a_ego for r in current),
      "brake_s": brake.t - first.t if brake is not None else None,
      "fcw": any(first.t <= r.t <= last.t + 1.0 and r.fcw for r in same_route),
    })
    current.clear()

  for row in rows:
    if current and (row.route != current[-1].route or row.t - current[-1].t > GAP):
      close()
    if is_close(row):
      current.append(row)
    else:
      close()
  close()

  bands = {name: {"episodes": 0, "seconds": 0.0, "op_long": 0, "fcw": 0, "driver_brake": 0} for _, _, name in BANDS}
  for episode in episodes:
    name = next((name for lo, hi, name in BANDS if lo <= episode["start_mph"] < hi), BANDS[-1][2])
    band = bands[name]
    band["episodes"] += 1
    band["seconds"] += episode["duration_s"]
    band["op_long"] += episode["long_active"]
    band["fcw"] += episode["fcw"]
    band["driver_brake"] += episode["brake_s"] is not None
  return {"episodes": episodes, "bands": bands}


def format_report(summary):
  lines = []
  for name, band in summary["bands"].items():
    lines.append(f"  {name:8s} {band['episodes']} episodes, {band['seconds']:.2f} s | " +
                 f"openpilot long {band['op_long']}, FCW {band['fcw']}, driver brake {band['driver_brake']}")
  lines.append(f"close calls (TTC < {TTC_MAX:g} s): {len(summary['episodes'])}")
  for episode in summary["episodes"]:
    accel, delay, brake = (episode[key] for key in ("min_accel", "accel_delay_s", "brake_s"))
    command = "-" if accel is None else f"{accel:.2f} m/s²"
    delay_text = "-" if delay is None else f"{delay:.2f} s"
    brake_text = "none" if brake is None else f"{brake:.2f} s"
    lines.append(f"  {episode['route']} {episode['start_min']:.1f} min | {episode['duration_s']:.2f} s, " +
                 f"{episode['start_mph']:.1f} mph, TTC {episode['min_ttc']:.2f} s, gap {episode['min_d_rel']:.1f} m | " +
                 f"long {'yes' if episode['long_active'] else 'no'}, command {command} at {delay_text}, " +
                 f"min aTarget {episode['min_a_target']:.2f}, min aEgo {episode['min_a_ego']:.2f}, " +
                 f"driver brake {brake_text}, FCW {'yes' if episode['fcw'] else 'no'}")
  return lines


def main():
  rows = []
  for prefix in sys.argv[1:]:
    route = os.path.basename(prefix.rstrip("/\\"))
    files = sorted(glob.glob(f"{prefix}--*/rlog.zst"), key=lambda f: int(re.search(r"--(\d+)[\\/]rlog\.zst$", f).group(1)))
    with ProcessPoolExecutor() as executor:
      for segment in executor.map(read_seg, files, [route] * len(files)):
        rows.extend(segment)
  print(f"radarState frames: {len(rows)}")
  for line in format_report(summarize(rows)):
    print(line)


if __name__ == "__main__":
  main()
