# How often would the road-edge block (RoadEdgeLaneChangeController, sunnypilot #2049) stop a lane change on recorded drives?
# The block is off by default, so the logged modelDataV2SP.left/rightLaneChangeEdgeBlock are always false. This replays the shipped
# controller (openpilot/sunnypilot/selfdrive/controls/lib/relc.py, forced on, never edited) over every modelV2 frame instead.
# Per preLaneChange episode: when, mph, direction, whether it reached laneChangeStarting, the logged block, whether the block WOULD
# have applied, and whether the driver pushed the wheel toward that side (the nudge, as in desire_helper.py).
# usage: lane_change_report.py <route prefix> [<route prefix> ...]
import glob
import os
import re
import sys
import typing
from concurrent.futures import ProcessPoolExecutor
from types import SimpleNamespace
from unittest import mock

DT = 0.05  # modelV2 runs at 20 Hz, and relc steps by DT_MDL per update; one row = one modelV2 message
MPH = 2.237
GAP = 0.2  # a time step larger than this between rows of one route ends an episode and restarts the controller
PRE, STARTING = "preLaneChange", "laneChangeStarting"
RELC_MODULE = "openpilot.sunnypilot.selfdrive.controls.lib.relc"


class Row(typing.NamedTuple):
  route: str
  t: float
  mph: float
  v_ego: float
  state: str  # modelV2.meta.laneChangeState
  direction: str  # modelV2.meta.laneChangeDirection: left, right or none
  edge_stds: tuple  # modelV2.roadEdgeStds (left, right)
  lane_probs: tuple  # modelV2.laneLineProbs (4 values)
  edge_y: tuple | None  # first y of the left and right roadEdges, None when the model gave no edges
  left_block: bool  # logged modelDataV2SP.leftLaneChangeEdgeBlock
  right_block: bool
  pressed: bool  # carState.steeringPressed
  torque: float  # carState.steeringTorque


def read_seg(fn, route):
  from openpilot.tools.lib.logreader import LogReader

  out = []
  v, pressed, torque, left_block, right_block = 0.0, False, 0.0, False, False
  seen_car = False
  try:
    for m in LogReader(fn):
      w = m.which()
      if w == "carState":
        cs = m.carState
        v, pressed, torque = cs.vEgo, cs.steeringPressed, cs.steeringTorque
        seen_car = True
      elif w == "modelDataV2SP":
        left_block, right_block = m.modelDataV2SP.leftLaneChangeEdgeBlock, m.modelDataV2SP.rightLaneChangeEdgeBlock
      elif w == "modelV2" and seen_car:
        md = m.modelV2
        if len(md.roadEdgeStds) < 2 or len(md.laneLineProbs) < 4:
          continue
        edges = md.roadEdges
        edge_y = (edges[0].y[0], edges[1].y[0]) if len(edges) == 2 and len(edges[0].y) and len(edges[1].y) else None
        out.append(Row(route, m.logMonoTime * 1e-9, v * MPH, v, str(md.meta.laneChangeState), str(md.meta.laneChangeDirection),
                       (md.roadEdgeStds[0], md.roadEdgeStds[1]), tuple(md.laneLineProbs)[:4], edge_y,
                       left_block, right_block, pressed, torque))
  except Exception as e:
    print(f"  ! {fn}: {type(e).__name__}"[:120])
  return out


class _ParamsOn:
  # stands in for Params while relc is built, so the shipped controller starts enabled and never touches the real params
  def get_bool(self, key):
    return True


def make_relc():
  import importlib

  relc = importlib.import_module(RELC_MODULE)
  with mock.patch.object(relc, "Params", _ParamsOn):
    controller = relc.RoadEdgeLaneChangeController()
  controller.enabled = True
  return controller


def would_blocks(rows, make_controller):
  # the controller is stateful (1 s reaction timer), so it runs over every frame in order and restarts at each route or time gap
  out = []
  ctl, prev = None, None
  for r in rows:
    if ctl is None or r.route != prev.route or r.t - prev.t > GAP:
      ctl = make_controller()
    edges = [SimpleNamespace(y=[y]) for y in r.edge_y] if r.edge_y is not None else None
    ctl.update(r.edge_stds, r.lane_probs, r.v_ego, edges)
    out.append((bool(ctl.left_edge_detected), bool(ctl.right_edge_detected)))
    prev = r
  return out


def _side(r, left, right):
  return left if r.direction == "left" else right if r.direction == "right" else False


def _nudged(r):
  # desire_helper: steeringPressed and steeringTorque > 0 for a left lane change, < 0 for a right one
  return r.pressed and ((r.torque > 0 and r.direction == "left") or (r.torque < 0 and r.direction == "right"))


def dwells(rows):
  # seconds each row stands for: the time to the next row of the same route, at most GAP; the last row of a route counts DT
  nexts = [*rows[1:], None][:len(rows)]
  return [DT if nxt is None or nxt.route != r.route else min(nxt.t - r.t, GAP) for r, nxt in zip(rows, nexts, strict=True)]


def summarize(rows, make_controller=make_relc):
  blocks = would_blocks(rows, make_controller)
  first_t = {}
  for r in rows:
    first_t.setdefault(r.route, r.t)

  episodes = []
  cur = []  # (row, would_left, would_right, seconds the row stands for)

  def close(nxt):
    if not cur:
      return
    first, last = cur[0][0], cur[-1][0]
    would = [_side(r, wl, wr) for r, wl, wr, _ in cur]
    episodes.append({
      "route": first.route, "start_min": (first.t - first_t[first.route]) / 60, "mph": first.mph, "direction": first.direction,
      "duration_s": sum(d for *_, d in cur),
      "completed": nxt is not None and nxt.route == last.route and nxt.t - last.t <= GAP and nxt.state == STARTING,
      "logged_block": any(_side(r, r.left_block, r.right_block) for r, _, _, _ in cur),
      "would_block": any(would), "would_block_s": sum(d for w, (*_, d) in zip(would, cur, strict=True) if w),
      "would_block_at_end": would[-1],
      "nudged": any(_nudged(r) for r, _, _, _ in cur),
      "nudged_into_block": any(w and _nudged(r) for (r, _, _, _), w in zip(cur, would, strict=True)),
    })
    cur.clear()

  for r, (wl, wr), dwell in zip(rows, blocks, dwells(rows), strict=True):
    if cur and (r.route != cur[-1][0].route or r.t - cur[-1][0].t > GAP):
      close(None)
    if r.state == PRE:
      cur.append((r, wl, wr, dwell))
    else:
      close(r)
  close(None)

  done = [e for e in episodes if e["completed"]]
  return {
    "attempts": len(episodes),
    "completed": len(done),
    "logged_block": sum(e["logged_block"] for e in episodes),
    "would_block": sum(e["would_block"] for e in episodes),
    "would_stop": sum(e["would_block_at_end"] for e in done),  # block up on the last prompt frame of a lane change that went through
    "nudged_into_block": sum(e["nudged_into_block"] for e in episodes),  # what a nudge override (#2049) would let through
    "episodes": episodes,
  }


def format_report(summary):
  yn = {True: "yes", False: "no"}
  lines = [f"lane-change attempts (preLaneChange episodes): {summary['attempts']}",
           f"  completed (reached laneChangeStarting): {summary['completed']}",
           f"  logged edge block: {summary['logged_block']} (0 while RoadEdgeLaneChangeEnabled is off)",
           f"  edge block would have applied: {summary['would_block']}",
           f"  would have stopped a lane change that went through: {summary['would_stop']}",
           f"  driver nudged toward the side while the block was up: {summary['nudged_into_block']}"]
  for e in summary["episodes"]:
    lines.append(f"  {e['route']} {e['start_min']:.1f} min | {e['mph']:.0f} mph | {e['direction']} | {e['duration_s']:.1f} s | " +
                 f"started {yn[e['completed']]} | logged block {yn[e['logged_block']]} | would block {yn[e['would_block']]} " +
                 f"({e['would_block_s']:.1f} s) | nudge {yn[e['nudged']]}")
  return lines


def main():
  rows = []
  for prefix in sys.argv[1:]:
    route = os.path.basename(prefix.rstrip("/\\"))
    files = sorted(glob.glob(f"{prefix}--*/rlog.zst"), key=lambda f: int(re.search(r"--(\d+)[\\/]rlog\.zst$", f).group(1)))
    with ProcessPoolExecutor() as ex:
      for seg in ex.map(read_seg, files, [route] * len(files)):
        rows.extend(seg)
  print(f"modelV2 frames: {len(rows)} ({len(rows) * DT / 60:.0f} min)")
  if not rows:
    return
  for line in format_report(summarize(rows)):
    print(line)


if __name__ == "__main__":
  main()
