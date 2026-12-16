# Brake hold, openpilot stops and launches across drives: what the van actually does at the ends of a stop.
# usage: stop_launch_report.py <route prefix> [<route prefix> ...]
#  - brake hold: when CarState.brakeHoldActive turns on, and whether openpilot long was active then
#  - stops: openpilot-long stops to standstill: decel in the last 1.5 s, peak jerk, how long "stopping" ran
#    (from logMonoTime: since longControlState last became 'stopping', up to standstill)
#  - launches: openpilot-long launches from standstill: delay to move, accel in the first 3 s, and what
#    the shipped green-light launch (launch_boost.GreenLightLaunch, fed every frame like the planner) asked for in the second before moving
import glob
import sys
import typing
from concurrent.futures import ProcessPoolExecutor

import numpy as np

ACTION_T = 0.55  # Odyssey actuator delay 0.5 s + one model step, as launch_eval.py
STOP_WINDOW = 1.5  # s before standstill that the stop's decel and jerk are read over
LAUNCH_WINDOW = 3.0  # s after leaving standstill that a launch is read over
LAUNCH_LOOKBACK = 1.0  # s before leaving standstill that the plan and the green-light ask are read over


class Model(typing.NamedTuple):
  v_x: list
  a_x: list
  should_stop: bool
  desired_a: float


class Row(typing.NamedTuple):
  t: float  # logMonoTime, s
  v: float  # vEgo
  a: float  # aEgo
  standstill: bool
  hold: bool  # carState.brakeHoldActive
  brake: bool
  gas: bool
  long_on: bool  # carControl.longActive
  lcs: str  # longControlState
  accel: float  # commanded accel
  plan_a: float  # longitudinalPlan.aTarget
  exp: bool  # experimental mode
  model: Model | None
  e2e: bool


def green_light_accel(frames, action_t=ACTION_T):
  """One GreenLightLaunch fed every frame in order, as the planner and launch_eval.py run it.
  frames: (standstill, v_ego, is_e2e, a_e2e, should_stop, model_v, model_a) per frame. Returns [(ask, active), ...]."""
  from openpilot.selfdrive.controls.lib.launch_boost import GreenLightLaunch  # lazy: analyze_rows takes any stand-in

  launch = GreenLightLaunch()
  out = []
  for standstill, v_ego, is_e2e, a_e2e, should_stop, model_v, model_a in frames:
    ask = launch.update(standstill, v_ego, is_e2e, a_e2e, should_stop, model_v, model_a, action_t)
    out.append((ask, launch.active))
  return out


def read_route_seg(fn):
  from openpilot.tools.lib.logreader import LogReader  # lazy: the report's launch logic is testable without the log tooling
  rows, model = [], None
  cc = {"long": False, "lcs": "", "accel": 0.0}
  ss = {"enabled": False, "exp": False}
  plan_a = 0.0
  e2e = False
  try:
    for m in LogReader(fn):
      w = m.which()
      t = m.logMonoTime * 1e-9
      if w == "carControl":
        cc = {"long": m.carControl.longActive, "lcs": str(m.carControl.actuators.longControlState), "accel": m.carControl.actuators.accel}
      elif w == "selfdriveState":
        ss = {"enabled": m.selfdriveState.enabled, "exp": m.selfdriveState.experimentalMode}
      elif w == "longitudinalPlan":
        plan_a = m.longitudinalPlan.aTarget
      elif w == "longitudinalPlanSP":
        dec = m.longitudinalPlanSP.dec
        e2e = ss["exp"] and (not dec.active or str(dec.state) == "blended")
      elif w == "modelV2":
        md = m.modelV2
        model = Model(list(md.velocity.x), list(md.acceleration.x), bool(md.action.shouldStop), float(md.action.desiredAcceleration))
      elif w == "carState":
        cs = m.carState
        rows.append(Row(t, cs.vEgo, cs.aEgo, cs.standstill, bool(getattr(cs, "brakeHoldActive", False)), cs.brakePressed,
                        cs.gasPressed, cc["long"], cc["lcs"], cc["accel"], plan_a, ss["exp"], model, e2e))
  except Exception as e:
    print(f"  ! {fn}: {type(e).__name__}: {e}"[:160])
  return rows


def _first_within(rows, i, secs):
  """Index of the earliest row at most secs before row i (i itself if none): the window rows[lo:i] is time-based."""
  lo = i
  while lo > 0 and rows[i].t - rows[lo - 1].t <= secs:
    lo -= 1
  return lo


def stopping_seconds(rows, i):
  """Seconds from when longControlState last became 'stopping' up to row i (the standstill row), from logMonoTime.
  0.0 if it was not in 'stopping' right before standstill. No row-count window, so no cap and no assumed frame rate."""
  j = i if rows[i].lcs == "stopping" else i - 1
  if j < 0 or rows[j].lcs != "stopping":
    return 0.0
  while j > 0 and rows[j - 1].lcs == "stopping":
    j -= 1
  return rows[i].t - rows[j].t


def analyze_rows(rows, green_light=green_light_accel):
  """rows: Row list of one route in time order. Returns (holds, stops, launches) as main() prints them.
  green_light(frames) -> [(ask, active), ...] is the green-light launch run over every frame; tests pass a stand-in."""
  if not rows:
    return [], [], []
  t0 = rows[0].t
  gl_out = green_light([(r.standstill, r.v, r.e2e, r.model.desired_a if r.model else 0.0, r.model.should_stop if r.model else False,
                         r.model.v_x if r.model else [], r.model.a_x if r.model else []) for r in rows])
  holds, stops, launches = [], [], []
  prev = rows[0]
  for i, r in enumerate(rows[1:], 1):
    if r.hold and not prev.hold:
      holds.append((r.t - t0, r.long_on, r.brake, r.standstill))
    # stop: openpilot long reaches standstill
    if r.standstill and not prev.standstill and r.long_on:
      win = rows[_first_within(rows, i, STOP_WINDOW):i]
      if win:
        acc_e = np.array([x.a for x in win])
        ts = np.array([x.t for x in win])
        jerk = np.abs(np.diff(acc_e) / np.maximum(np.diff(ts), 1e-3)) if len(win) > 2 else np.array([0.0])
        stops.append((r.t - t0, float(acc_e.min()), float(acc_e[-1]), float(np.percentile(jerk, 95)), stopping_seconds(rows, i),
                      any(x.brake for x in win), r.exp))
    # launch: leaving standstill with openpilot long, no gas
    if prev.standstill and not r.standstill and r.long_on:
      end = i
      while end < len(rows) and rows[end].t - r.t <= LAUNCH_WINDOW:
        end += 1
      win = rows[i:end]
      acc_a = np.array([x.a for x in win])
      cmd = np.array([x.accel for x in win])
      gas_used = any(x.gas for x in win)
      # what green-light launch would have asked for in the second before moving
      lo = _first_within(rows, i, LAUNCH_LOOKBACK)
      before = [x for x in rows[lo:i] if x.model is not None]
      gl = [gl_out[j][0] for j in range(lo, i) if gl_out[j][1]]
      launches.append((r.t - t0, float(acc_a.mean()), float(cmd.mean()), float(cmd.max()), win[-1].v * 2.237, gas_used,
                       max(gl) if gl else None, float(np.mean([x.plan_a for x in before])) if before else None, r.exp))
    prev = r
  return holds, stops, launches


def analyze(prefix):
  files = sorted(glob.glob(f"{prefix}--*/rlog.zst"), key=lambda f: int(f.split("--")[-1].split("/")[0]))
  with ProcessPoolExecutor() as ex:
    rows = [r for seg in ex.map(read_route_seg, files) for r in seg]
  return analyze_rows(rows)


def main():
  all_h, all_s, all_l = 0, [], []
  for prefix in sys.argv[1:]:
    holds, stops, launches = analyze(prefix)
    name = prefix.rsplit("/", 1)[-1]
    print(f"=== {name}: brake-hold-on events {len(holds)}, op stops {len(stops)}, op launches {len(launches)}")
    for h in holds:
      print(f"  brake hold on at {h[0] / 60:6.1f} min | op long {'ON' if h[1] else 'off'} | brake pressed {h[2]} | standstill {h[3]}")
    for s in stops:
      print(f"  stop  {s[0] / 60:6.1f} min | min aEgo {s[1]:5.2f} | aEgo at stop {s[2]:5.2f} | jerk p95 {s[3]:4.1f} m/s3 | " +
            f"stopping state {s[4]:3.1f}s | you braked {s[5]} | exp {s[6]}")
    for la in launches:
      gl = f"{la[6]:4.2f}" if la[6] is not None else "  - "
      pa = f"{la[7]:4.2f}" if la[7] is not None else "  - "
      print(f"  launch {la[0] / 60:6.1f} min | 3 s: aEgo {la[1]:4.2f} cmd mean {la[2]:4.2f} max {la[3]:4.2f} -> {la[4]:4.1f} mph | " +
            f"gas {la[5]} | plan before {pa} | green-light would ask {gl} | exp {la[8]}")
    all_h += len(holds)
    all_s += stops
    all_l += launches
  print(f"\nTOTAL brake-hold-on {all_h}, op stops {len(all_s)}, op launches {len(all_l)}")
  if all_s:
    print(f"  stops: median aEgo at stop {np.median([s[2] for s in all_s]):.2f}, median jerk p95 {np.median([s[3] for s in all_s]):.1f}, " +
          f"you braked in {sum(s[5] for s in all_s)}")
  if all_l:
    gl = [la[6] for la in all_l if la[6] is not None]
    print(f"  launches: median 3 s aEgo {np.median([la[1] for la in all_l]):.2f}, with gas {sum(la[5] for la in all_l)}, " +
          f"green-light would raise the ask in {len(gl)} (median {np.median(gl) if gl else 0:.2f})")


if __name__ == "__main__":
  main()
