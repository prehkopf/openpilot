# Compare recorded lane-change attempts with the road-edge block and the driver's steering nudge.
# usage: lane_change_report.py <route prefix> [<route prefix> ...]
import glob
import importlib.util
import os
import re
import sys
import typing
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

MPH = 2.237
GAP = 0.2
DT_MDL_EXPECTED = 0.05
ROOT = Path(__file__).resolve().parents[3]
RELC_PATH = ROOT / "openpilot/sunnypilot/selfdrive/controls/lib/relc.py"


class Row(typing.NamedTuple):
  route: str
  t: float
  v_ego: float
  state: str
  direction: str
  steering_pressed: bool
  steering_torque: float
  logged_left: bool
  logged_right: bool
  road_edge_stds: tuple
  lane_line_probs: tuple
  road_edge_y0: tuple | None


def read_seg(fn, route):
  from openpilot.tools.lib.logreader import LogReader

  rows = []
  seen_car = pressed = logged_left = logged_right = False
  v_ego = torque = 0.0
  try:
    for msg in LogReader(fn):
      kind = msg.which()
      if kind == "carState":
        car = msg.carState
        v_ego, pressed, torque = car.vEgo, car.steeringPressed, car.steeringTorque
        seen_car = True
      elif kind == "modelDataV2SP":
        sp = msg.modelDataV2SP
        logged_left, logged_right = sp.leftLaneChangeEdgeBlock, sp.rightLaneChangeEdgeBlock
      elif kind == "modelV2" and seen_car:
        model = msg.modelV2
        edges = model.roadEdges
        y0 = (edges[0].y[0], edges[1].y[0]) if len(edges) == 2 and len(edges[0].y) and len(edges[1].y) else None
        rows.append(Row(route, msg.logMonoTime * 1e-9, v_ego, str(model.meta.laneChangeState), str(model.meta.laneChangeDirection),
                        pressed, torque, logged_left, logged_right, tuple(model.roadEdgeStds), tuple(model.laneLineProbs), y0))
  except Exception as exc:
    print(f"  ! {fn}: {type(exc).__name__}"[:120])
  return rows


def load_relc():
  class Params:
    def get_bool(self, key):
      return key == "RoadEdgeLaneChangeEnabled"

  params = ModuleType("openpilot.common.params")
  params.Params = Params
  realtime = ModuleType("openpilot.common.realtime")
  realtime.DT_MDL = DT_MDL_EXPECTED
  if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
  # Keep the real constants and numpy loaded when the temporary dependency stubs are removed.
  importlib.import_module("openpilot.common.constants")
  with patch.dict(sys.modules, {params.__name__: params, realtime.__name__: realtime}):
    spec = importlib.util.spec_from_file_location("_relc_replay", RELC_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
  return module


def _new_segment(row, prev):
  return prev is None or row.route != prev.route or row.t - prev.t > GAP


def simulate_edges(rows):
  relc = load_relc()
  result = []
  prev = None
  for row in rows:
    if _new_segment(row, prev):
      controller = relc.RoadEdgeLaneChangeController()
    edges = None if row.road_edge_y0 is None else [SimpleNamespace(y=[y]) for y in row.road_edge_y0]
    controller.update(list(row.road_edge_stds), list(row.lane_line_probs), row.v_ego, edges)
    result.append((controller.left_edge_detected, controller.right_edge_detected))
    prev = row
  return result


def torque_toward(row, direction):
  return row.steering_pressed and ((row.steering_torque > 0 and direction == "left") or (row.steering_torque < 0 and direction == "right"))


def _attempt(rows, simulated, first_route_time):
  first = rows[0]
  direction = next((r.direction for r in rows if r.direction != "none"), "none")
  side = {"left": 0, "right": 1}.get(direction)
  pre = [i for i, r in enumerate(rows) if r.state == "preLaneChange"]
  starting = next((i for i, r in enumerate(rows) if r.state == "laneChangeStarting"), None)
  last_pre = pre[-1] if starting is not None else None
  return {
    "route": first.route,
    "start_min": (first.t - first_route_time) / 60,
    "mph": first.v_ego * MPH,
    "direction": direction,
    "reached_starting": starting is not None,
    "logged_block": side is not None and any((rows[i].logged_left, rows[i].logged_right)[side] for i in pre),
    "would_block": side is not None and any(simulated[i][side] for i in pre),
    "would_stop": side is not None and last_pre is not None and bool(simulated[last_pre][side]),
    "nudge": any(torque_toward(rows[i], direction) for i in pre),
    "nudge_at_start": last_pre is not None and torque_toward(rows[last_pre], direction),
  }


def summarize(rows):
  simulated = simulate_edges(rows) if rows else []
  episodes = []
  first_route_times = {}
  start = None
  prev = None
  for i, row in enumerate(rows):
    first_route_times.setdefault(row.route, row.t)
    pre = row.state == "preLaneChange"
    new_segment = _new_segment(row, prev)
    new_attempt = pre and (new_segment or prev.state != "preLaneChange")
    if start is not None and (new_segment or new_attempt or row.state == "off"):
      episodes.append(_attempt(rows[start:i], simulated[start:i], first_route_times[rows[start].route]))
      start = None
    if new_attempt:
      start = i
    prev = row
  if start is not None:
    episodes.append(_attempt(rows[start:], simulated[start:], first_route_times[rows[start].route]))

  by_direction = {d: {"attempts": 0, "would_stop": 0} for d in ("left", "right")}
  for episode in episodes:
    direction = episode["direction"]
    if direction in by_direction:
      by_direction[direction]["attempts"] += 1
      by_direction[direction]["would_stop"] += episode["would_stop"]
  return {
    "attempts": len(episodes),
    "completed": sum(e["reached_starting"] for e in episodes),
    "would_block": sum(e["would_block"] for e in episodes),
    "would_stop": sum(e["would_stop"] for e in episodes),
    "would_stop_nudged": sum(e["would_stop"] and e["nudge_at_start"] for e in episodes),
    "logged_block": sum(e["logged_block"] for e in episodes),
    "by_direction": by_direction,
    "episodes": episodes,
  }


def format_report(summary):
  lines = [f"lane-change attempts: {summary['attempts']} | completed {summary['completed']} | " +
           f"road-edge block would apply {summary['would_block']} | would stop a completed change {summary['would_stop']} " +
           f"(driver nudging {summary['would_stop_nudged']}) | logged block {summary['logged_block']}"]
  for direction, counts in summary["by_direction"].items():
    lines.append(f"  {direction}: {counts['attempts']} attempts, would stop {counts['would_stop']}")
  for e in summary["episodes"]:
    flags = ("reached_starting", "logged_block", "would_block", "would_stop", "nudge", "nudge_at_start")
    values = " | ".join(f"{flag.replace('_', ' ')} {'yes' if e[flag] else 'no'}" for flag in flags)
    lines.append(f"  {e['route']} {e['start_min']:.1f} min | {e['mph']:.1f} mph | {e['direction']} | {values}")
  return lines


def main():
  rows = []
  for prefix in sys.argv[1:]:
    route = os.path.basename(prefix.rstrip("/\\"))
    files = sorted(glob.glob(f"{prefix}--*/rlog.zst"), key=lambda f: int(re.search(r"--(\d+)[\\/]rlog\.zst$", f).group(1)))
    with ProcessPoolExecutor() as executor:
      for segment in executor.map(read_seg, files, [route] * len(files)):
        rows.extend(segment)
  print(f"modelV2 frames: {len(rows)}")
  if rows:
    for line in format_report(summarize(rows)):
      print(line)


if __name__ == "__main__":
  main()
