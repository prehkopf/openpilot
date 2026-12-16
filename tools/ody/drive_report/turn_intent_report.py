# Turn or lane change? Re-score DesireHelper's turn-intent brake window (desire_helper.TURN_INTENT_BRAKE_WINDOW) on recorded drives.
# Each route is fed through the shipped DesireHelper twice: as shipped, and with the brake window at 0 (the turn-intent block off).
# Every laneChangeStarting start in either run is listed with time, speed, braking in the previous 2 s, the heading change over the
# next ~8 s and which run started it. Starts with a large heading change are turns; the rest are lane changes. Analysis only.
# usage: turn_intent_report.py [--mode N] <route prefix> [<route prefix> ...]
#   Runs inside OpenpilotPrefix with AutoLaneChangeTimer set to the mode the drive recorded (initData), or --mode N.
#
# Choices (card RP-43 left them open):
#  - heading source: liveLocationKalman.angularVelocityCalibrated z (yaw rate, vehicle aligned), summed over HEADING_WINDOW.
#    It is logged on every drive and does not depend on the model or the steering angle.
#  - classifier: |heading change| >= TURN_HEADING_DEG is a turn. A lane change nets a few degrees; a turn at an intersection about 90.
#  - inputs: one DesireHelper step per modelV2 message (20 Hz, what modeld does) with the latest carState, carControl.latActive and
#    laneChangeProb = desireState[laneChangeLeft] + desireState[laneChangeRight]. Edge detection is left off (False).
import argparse
import contextlib
import glob
import math
import sys
import typing
from concurrent.futures import ProcessPoolExecutor
from types import SimpleNamespace

MPH = 2.237
BRAKE_LOOKBACK = 2.0     # s; "braked" = brakePressed in this long before the start (the shipped TURN_INTENT_BRAKE_WINDOW)
HEADING_WINDOW = 8.0     # s after a start over which the heading change is summed
TURN_HEADING_DEG = 30.0  # |heading change| at or above this is a turn, below is a lane change
GAP = 0.2                # a time step larger than this between frames adds no heading
MODE_PARAM = "AutoLaneChangeTimer"
DEFAULT_MODE = 0         # AutoLaneChangeMode.NUDGE, the param's default
SHIPPED, ZERO = "shipped", "window-0"
KINDS = ("turn", "lane change", "unknown")


class Frame(typing.NamedTuple):
  t: float
  v_ego: float
  brake: bool
  left: bool
  right: bool
  steer_pressed: bool
  steer_torque: float
  left_bsm: bool
  right_bsm: bool
  lat_active: bool
  lane_change_prob: float
  yaw_rate: float | None  # rad/s, None until liveLocationKalman has reported


class Event(typing.NamedTuple):
  t: float           # s since the first frame of the route, at the earliest start of the blinker episode
  mph: float
  braked: bool
  heading_deg: float | None
  kind: str
  started_by: str    # "both", "shipped only" or "window-0 only"


def carstate_of(f):
  return SimpleNamespace(vEgo=f.v_ego, brakePressed=f.brake, leftBlinker=f.left, rightBlinker=f.right, steeringPressed=f.steer_pressed,
                         steeringTorque=f.steer_torque, leftBlindspot=f.left_bsm, rightBlindspot=f.right_bsm)


@contextlib.contextmanager
def helper_for(module, window=None):
  """A fresh DesireHelper from `module` (desire_helper). Yields step(frame) -> True while laneChangeStarting.
  window replaces module.TURN_INTENT_BRAKE_WINDOW for the whole run (None keeps what is shipped). The helper reads the constant at
  construction and on every update, so this is the same as shipping that value. The constant is put back on exit."""
  shipped = module.TURN_INTENT_BRAKE_WINDOW
  if window is not None:
    module.TURN_INTENT_BRAKE_WINDOW = window
  try:
    helper = module.DesireHelper()

    def step(f):
      helper.update(carstate_of(f), f.lat_active, f.lane_change_prob)
      return helper.lane_change_state == module.LaneChangeState.laneChangeStarting
    yield step
  finally:
    module.TURN_INTENT_BRAKE_WINDOW = shipped


def shipped_helper(window=None):
  from openpilot.selfdrive.controls.lib import desire_helper  # lazy: needs the built tree (params library)
  return helper_for(desire_helper, window)


def run_starts(frames, make_helper, window):
  """Indices of the frames where laneChangeStarting begins."""
  starts, prev = [], False
  with make_helper(window) as step:
    for i, f in enumerate(frames):
      now = step(f)
      if now and not prev:
        starts.append(i)
      prev = now
  return starts


def blinker_episodes(frames):
  """Per frame, the index where its one-blinker stretch began (None with no blinker or both). A side change starts a new stretch."""
  out, ep, side = [], None, None
  for i, f in enumerate(frames):
    now = (f.left, f.right) if f.left != f.right else None
    if now is None:
      ep = None
    elif now != side:
      ep = i
    side = now
    out.append(ep)
  return out


def braked_before(frames, i, lookback=BRAKE_LOOKBACK):
  return any(f.brake for f in frames[:i + 1] if frames[i].t - f.t <= lookback)


def heading_change(frames, i, window=HEADING_WINDOW):
  """Degrees turned in the `window` s from frame i (yaw rate summed over the frame steps). None when the yaw rate is missing."""
  total = 0.0
  for a, b in zip(frames[i:], frames[i + 1:], strict=False):
    if b.t - frames[i].t > window:
      break
    if a.yaw_rate is None:
      return None
    if b.t - a.t <= GAP:
      total += a.yaw_rate * (b.t - a.t)
  return math.degrees(total)


def kind_of(heading_deg):
  if heading_deg is None:
    return "unknown"
  return "turn" if abs(heading_deg) >= TURN_HEADING_DEG else "lane change"


def events(frames, shipped, zero):
  """One event per blinker episode with a start in either run, taken at the earliest of the two runs' first starts in it."""
  episode = blinker_episodes(frames)
  first = {}
  for run, starts in ((SHIPPED, shipped), (ZERO, zero)):
    for i in starts:
      first.setdefault(episode[i], {}).setdefault(run, i)
  out = []
  for runs in first.values():
    i = min(runs.values())
    heading = heading_change(frames, i)
    by = "both" if len(runs) == 2 else f"{next(iter(runs))} only"
    out.append(Event(frames[i].t - frames[0].t, frames[i].v_ego * MPH, braked_before(frames, i), heading, kind_of(heading), by))
  return sorted(out)


def summarize(evs):
  """Per kind: starts, how many the shipped run started, how many the window-0 run started."""
  out = {k: {"total": 0, SHIPPED: 0, ZERO: 0} for k in KINDS}
  for e in evs:
    s = out[e.kind]
    s["total"] += 1
    s[SHIPPED] += e.started_by in ("both", f"{SHIPPED} only")
    s[ZERO] += e.started_by in ("both", f"{ZERO} only")
  return out


def lane_change_mode(params, default=DEFAULT_MODE):
  """AutoLaneChangeTimer out of initData.params ({key: bytes})."""
  try:
    return int(params[MODE_PARAM])
  except (KeyError, TypeError, ValueError):
    return default


def read_seg(fn):
  from openpilot.cereal import log  # lazy: the analysis is testable without the log tooling or a built tree
  from openpilot.tools.lib.logreader import LogReader

  frames, params = [], {}
  cs, lat, yaw = None, False, None
  try:
    for m in LogReader(fn):
      w = m.which()
      if w == "initData":
        params = {e.key: e.value for e in m.initData.params.entries}
      elif w == "carState":
        c = m.carState
        cs = (c.vEgo, c.brakePressed, c.leftBlinker, c.rightBlinker, c.steeringPressed, c.steeringTorque, c.leftBlindspot, c.rightBlindspot)
      elif w == "carControl":
        lat = m.carControl.latActive
      elif w == "liveLocationKalman":
        av = m.liveLocationKalman.angularVelocityCalibrated
        if av.valid and len(av.value) >= 3:
          yaw = av.value[2]
      elif w == "modelV2" and cs is not None:
        ds = m.modelV2.meta.desireState
        prob = ds[log.Desire.laneChangeLeft] + ds[log.Desire.laneChangeRight] if len(ds) > log.Desire.laneChangeRight else 0.0
        frames.append(Frame(m.logMonoTime * 1e-9, *cs, lat, prob, yaw))
  except Exception as e:
    print(f"  ! {fn}: {type(e).__name__}: {e}"[:160])
  return frames, params


def analyze(prefix, mode=None):
  from openpilot.common.params import Params
  from openpilot.common.prefix import OpenpilotPrefix

  files = sorted(glob.glob(f"{prefix}--*/rlog.zst"), key=lambda f: int(f.split("--")[-1].split("/")[0]))
  with ProcessPoolExecutor() as ex:
    segs = list(ex.map(read_seg, files))
  frames = [f for fr, _ in segs for f in fr]
  params = next((p for _, p in segs if p), {})
  if mode is None:
    mode = lane_change_mode(params)
  if not frames:
    return mode, frames, []
  with OpenpilotPrefix():
    Params().put(MODE_PARAM, mode)
    shipped = run_starts(frames, shipped_helper, None)
    zero = run_starts(frames, shipped_helper, 0.0)
  return mode, frames, events(frames, shipped, zero)


def print_events(evs):
  for e in evs:
    heading = f"{abs(e.heading_deg):4.0f} deg" if e.heading_deg is not None else "   n/a   "
    print(f"  start {e.t / 60:6.1f} min | {e.mph:4.0f} mph | braked in prev {BRAKE_LOOKBACK:g} s {'yes' if e.braked else 'no ':3s} | " +
          f"heading {heading} | {e.kind:11s} | {e.started_by}")


def print_summary(evs):
  s = summarize(evs)
  print(f"  starts: shipped {sum(v[SHIPPED] for v in s.values())}, window-0 {sum(v[ZERO] for v in s.values())}")
  t, lc = s["turn"], s["lane change"]
  print(f"  turn-like (>= {TURN_HEADING_DEG:g} deg in {HEADING_WINDOW:g} s): {t['total']} | shipped started {t[SHIPPED]}, window-0 started {t[ZERO]} | " +
        f"shipped blocked {t['total'] - t[SHIPPED]}")
  print(f"  lane changes: {lc['total']} | shipped started {lc[SHIPPED]}, window-0 started {lc[ZERO]} | " +
        f"shipped kept {lc[SHIPPED]} of {lc['total']}")
  if s["unknown"]["total"]:
    print(f"  no heading (no liveLocationKalman yaw rate): {s['unknown']['total']}")


def main(argv=None):
  ap = argparse.ArgumentParser(description="Re-score DesireHelper's turn-intent brake window on recorded drives.")
  ap.add_argument("routes", nargs="+", metavar="route_prefix", help="rlogs/<route>, without the segment number")
  ap.add_argument("--mode", type=int, help=f"{MODE_PARAM} to run with (default: the one the drive recorded, else {DEFAULT_MODE})")
  args = ap.parse_args(argv)
  every = []
  for prefix in args.routes:
    mode, frames, evs = analyze(prefix, args.mode)
    print(f"=== {prefix.rsplit('/', 1)[-1]}: {len(frames)} model frames ({len(frames) / 20 / 60:.0f} min), {MODE_PARAM} {mode}")
    print_events(evs)
    print_summary(evs)
    every += evs
  if len(args.routes) > 1:
    print("\nTOTAL")
    print_summary(every)


if __name__ == "__main__":
  main(sys.argv[1:])
