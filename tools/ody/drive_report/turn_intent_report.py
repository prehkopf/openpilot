# Turn vs lane change on recorded drives. Replays the recorded inputs through the real DesireHelper twice: as shipped
# (TURN_INTENT_BRAKE_WINDOW = 2.0) and with the window at 0 (turn check off). Lists every laneChangeStarting start from either run,
# with the heading change over the next 8 s (integrated deviceMotion yaw rate), and counts turns, lane changes and unknown.
# Needs the Linux build (Params). usage: turn_intent_report.py <route prefix> [<route prefix> ...] [--turn-deg 45]
import argparse
import glob
import math
import os
import re
import typing
from concurrent.futures import ProcessPoolExecutor
from types import SimpleNamespace

DT = 0.05  # modelV2 runs at 20 Hz; one frame = one modelV2 message
MPH = 2.237
HEADING_S = 8.0
BRAKE_LOOKBACK_S = 2.0
TURN_DEG = 45.0
MATCH_S = 1.0
LC_PARAMS = ("AutoLaneChangeTimer", "AutoLaneChangeBsmDelay", "LaneTurnDesire", "LaneTurnValue")

Frame = typing.NamedTuple("Frame", [
  ("t", float), ("v", float), ("left", bool), ("right", bool), ("brake", bool), ("steer_pressed", bool),
  ("steer_torque", float), ("left_bsm", bool), ("right_bsm", bool), ("lat_active", bool), ("lc_prob", float),
  ("left_edge", bool), ("right_edge", bool), ("yaw", float | None),
])


def carstate_of(f):
  return SimpleNamespace(vEgo=f.v, leftBlinker=f.left, rightBlinker=f.right, brakePressed=f.brake, steeringPressed=f.steer_pressed,
                         steeringTorque=f.steer_torque, leftBlindspot=f.left_bsm, rightBlindspot=f.right_bsm)


def read_seg(fn):
  from openpilot.cereal import log
  from openpilot.tools.lib.logreader import LogReader

  params = None
  frames = []
  cs = None
  lat_active, left_edge, right_edge, yaw = False, False, False, None
  try:
    for m in LogReader(fn):
      w = m.which()
      if w == "initData" and params is None:
        params = {}
        for e in m.initData.params.entries:
          if e.key in LC_PARAMS and len(e.value) > 0:
            params[e.key] = bytes(e.value)
      elif w == "carState":
        cs = m.carState
      elif w == "carControl":
        lat_active = m.carControl.latActive
      elif w == "modelDataV2SP":
        left_edge = m.modelDataV2SP.leftLaneChangeEdgeBlock
        right_edge = m.modelDataV2SP.rightLaneChangeEdgeBlock
      elif w == "deviceMotion":
        yaw = m.deviceMotion.angularVelocityDevice.z
      elif w == "modelV2" and cs is not None:
        ds = m.modelV2.meta.desireState
        n = max(log.Desire.laneChangeLeft, log.Desire.laneChangeRight)
        prob = float(ds[log.Desire.laneChangeLeft] + ds[log.Desire.laneChangeRight]) if len(ds) > n else 0.0
        frames.append(Frame(m.logMonoTime * 1e-9, cs.vEgo, cs.leftBlinker, cs.rightBlinker, cs.brakePressed, cs.steeringPressed,
                            cs.steeringTorque, cs.leftBlindspot, cs.rightBlindspot, lat_active, prob, left_edge, right_edge, yaw))
  except Exception as e:
    print(f"  ! {fn}: {type(e).__name__}"[:120])
  return params, frames


def starts(frames, window=None):
  import openpilot.selfdrive.controls.lib.desire_helper as dh_mod
  from openpilot.cereal import log

  saved = dh_mod.TURN_INTENT_BRAKE_WINDOW
  if window is not None:
    dh_mod.TURN_INTENT_BRAKE_WINDOW = window
  out = []
  try:
    dh = dh_mod.DesireHelper()
    prev = dh.lane_change_state
    for i, f in enumerate(frames):
      dh.update(carstate_of(f), f.lat_active, f.lc_prob, f.left_edge, f.right_edge)
      st = dh.lane_change_state
      if st == log.LaneChangeState.laneChangeStarting and prev != st:
        out.append(i)
      prev = st
  finally:
    dh_mod.TURN_INTENT_BRAKE_WINDOW = saved
  return out


def simulate_route(frames, params):
  from openpilot.common.params import Params
  from openpilot.common.prefix import OpenpilotPrefix

  with OpenpilotPrefix():
    p = Params()
    for k, raw in (params or {}).items():
      try:
        p.put(k, p.cpp2python(k, raw))
      except Exception as e:
        print(f"  ! param {k} skipped: {type(e).__name__}")
    shipped = starts(frames)
    zero = starts(frames, 0.0)
  return shipped, zero


def braked_before(frames, i):
  t = frames[i].t
  return any(f.brake and t - BRAKE_LOOKBACK_S <= f.t <= t for f in frames)


def heading_deg(frames, i):
  t = frames[i].t
  win = [f for f in frames if t <= f.t < t + HEADING_S]
  have = [f for f in win if f.yaw is not None]
  if not win or len(have) * 2 < len(win):
    return None
  return abs(math.degrees(sum(f.yaw * DT for f in have)))


def merge_starts(frames, shipped, zero):
  if not frames:
    return []
  t0 = frames[0].t
  events = []
  used = set()
  for i in shipped:
    match = next((j for j in zero if j not in used and abs(frames[j].t - frames[i].t) <= MATCH_S), None)
    if match is not None:
      used.add(match)
    events.append((i, "both" if match is not None else "shipped"))
  events += [(j, "window 0") for j in zero if j not in used]
  out = [{"t": frames[i].t - t0, "mph": frames[i].v * MPH, "braked": braked_before(frames, i), "heading": heading_deg(frames, i), "run": run}
         for i, run in events]
  return sorted(out, key=lambda e: e["t"])


def classify(e, turn_deg=TURN_DEG):
  if e["heading"] is None:
    return "unknown"
  return "turn" if e["heading"] >= turn_deg else "lane change"


def summarize(events, turn_deg=TURN_DEG):
  out = {"shipped": {"turn": 0, "lane change": 0, "unknown": 0}, "window 0": {"turn": 0, "lane change": 0, "unknown": 0}}
  for e in events:
    c = classify(e, turn_deg)
    if e["run"] in ("both", "shipped"):
      out["shipped"][c] += 1
    if e["run"] in ("both", "window 0"):
      out["window 0"][c] += 1
  return out


def format_report(route, mode, events, turn_deg=TURN_DEG):
  lines = [f"{route} | AutoLaneChangeTimer {mode} | starts: {len(events)}"]
  for e in events:
    m, s = divmod(int(e["t"]), 60)
    head = "-" if e["heading"] is None else f"{e['heading']:.0f}"
    lines.append(f"  {m}:{s:02d} | {e['mph']:.1f} mph | braked {'yes' if e['braked'] else 'no'} | heading {head} deg | " +
                 f"{classify(e, turn_deg)} | {e['run']}")
  return lines


def main():
  ap = argparse.ArgumentParser()
  ap.add_argument("prefixes", nargs="+")
  ap.add_argument("--turn-deg", type=float, default=TURN_DEG)
  args = ap.parse_args()
  all_events = []
  for prefix in args.prefixes:
    route = os.path.basename(prefix.rstrip("/\\"))
    files = sorted(glob.glob(f"{prefix}--*/rlog.zst"), key=lambda f: int(re.search(r"--(\d+)[\\/]rlog\.zst$", f).group(1)))
    frames, params = [], None
    with ProcessPoolExecutor() as ex:
      for p, fr in ex.map(read_seg, files):
        if params is None and p:
          params = p
        frames.extend(fr)
    if not params:
      print(f"{route}: no lane-change params in the log, using defaults")
      params = {}
    if not frames:
      print(f"{route}: no frames")
      continue
    shipped, zero = simulate_route(frames, params)
    events = merge_starts(frames, shipped, zero)
    all_events.extend(events)
    mode = params.get("AutoLaneChangeTimer", b"default").decode(errors="replace")
    for line in format_report(route, mode, events, args.turn_deg):
      print(line)
  s = summarize(all_events, args.turn_deg)
  print(f"TOTAL (turn = heading >= {args.turn_deg:g} deg in {HEADING_S:g} s)")
  for run in ("shipped", "window 0"):
    c = s[run]
    print(f"  {run:8s} turns {c['turn']} | lane changes {c['lane change']} | unknown {c['unknown']}")


if __name__ == "__main__":
  main()
