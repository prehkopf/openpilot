import importlib
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "drive_report"))
import lane_change_report as lcr

ROOT = Path(__file__).resolve().parents[3]
DT = lcr.DT
PRE, STARTING, OFF = lcr.PRE, lcr.STARTING, "off"


def mk(t, state=PRE, direction="left", mph=50.0, stds=(0.9, 0.9), probs=(0.8, 0.8, 0.8, 0.8), edge_y=(-5.0, 5.0),
       left_block=False, right_block=False, pressed=False, torque=0.0, route="r1"):
  return lcr.Row(route, t, mph, mph / lcr.MPH, state, direction, stds, probs, edge_y, left_block, right_block, pressed, torque)


def run(n, t0=0.0, **kw):
  return [mk(t0 + i * DT, **kw) for i in range(n)]


class FakeRelc:
  # same interface as RoadEdgeLaneChangeController, no timers: an edge is "detected" while its std is below 0.5
  made = 0

  def __init__(self):
    FakeRelc.made += 1
    self.calls = []
    self.left_edge_detected = self.right_edge_detected = False

  def update(self, road_edge_stds, lane_line_probs, v_ego, road_edges=None):
    self.calls.append((road_edge_stds, lane_line_probs, v_ego, road_edges))
    self.left_edge_detected = road_edge_stds[0] < 0.5
    self.right_edge_detected = road_edge_stds[1] < 0.5


def summarize(rows):
  FakeRelc.made = 0
  return lcr.summarize(rows, FakeRelc)


class TestEpisodes(unittest.TestCase):
  def test_empty(self):
    s = summarize([])
    self.assertEqual((s["attempts"], s["completed"], s["would_block"], s["would_stop"], s["nudged_into_block"]), (0, 0, 0, 0, 0))
    self.assertEqual(s["episodes"], [])

  def test_no_prelane_rows(self):
    self.assertEqual(summarize(run(10, state=OFF))["attempts"], 0)

  def test_completed_and_abandoned(self):
    rows = run(20, state=OFF) + run(10, t0=1.0) + [mk(1.5, state=STARTING)] + run(10, t0=1.55, state=STARTING)
    rows += run(10, t0=2.5, state=OFF) + run(6, t0=3.0) + run(10, t0=3.3, state=OFF)
    s = summarize(rows)
    self.assertEqual((s["attempts"], s["completed"]), (2, 1))
    a, b = s["episodes"]
    self.assertTrue(a["completed"])
    self.assertFalse(b["completed"])
    self.assertAlmostEqual(a["start_min"], 1.0 / 60)
    self.assertAlmostEqual(a["duration_s"], 10 * DT)
    self.assertEqual((a["mph"], a["direction"]), (50.0, "left"))

  def test_episode_edges(self):
    # a gap ends the episode, and a laneChangeStarting row after the gap is not a completion
    rows = run(3) + [mk(1.0, state=STARTING)]
    s = summarize(rows)
    self.assertEqual((s["attempts"], s["completed"]), (1, 0))
    rows = run(3) + run(3, t0=1.0)
    self.assertEqual(summarize(rows)["attempts"], 2)
    # a route change ends it too, and the next route's first row is not a completion
    rows = run(3, route="r1") + [mk(0.15, state=STARTING, route="r2")]
    self.assertEqual(summarize(rows)["completed"], 0)
    rows = run(3, route="r1") + run(3, route="r2")
    self.assertEqual(summarize(rows)["attempts"], 2)
    # an episode running to the end of the data is closed and not complete
    self.assertEqual(summarize(run(3))["attempts"], 1)

  def test_durations_come_from_timestamps(self):
    # one dropped frame (0.15 missing, a 0.1 s step, still inside GAP): the row before the hole stands for 0.1 s, not DT
    blocked = {"stds": (0.1, 0.9)}
    rows = [mk(0.0, **blocked), mk(0.05, **blocked), mk(0.1, **blocked), mk(0.2), mk(0.25)]
    e = summarize(rows)["episodes"][0]
    self.assertAlmostEqual(e["duration_s"], 0.3)  # 0.05 + 0.05 + 0.1 + 0.05 + the last row's DT, not 5 * DT
    self.assertAlmostEqual(e["would_block_s"], 0.2)  # 3 blocked frames over 0.2 s, not 3 * DT
    # the last row counts the time to the next row of the route (here a laneChangeStarting row 0.1 s later), at most GAP
    e = summarize(run(2) + [mk(0.15, state=STARTING)])["episodes"][0]
    self.assertAlmostEqual(e["duration_s"], 0.15 - 0.0)
    e = summarize([mk(0.0), mk(0.05, state=OFF)] + [mk(0.15, route="r2")])["episodes"]
    self.assertAlmostEqual(e[0]["duration_s"], DT)
    self.assertAlmostEqual(e[1]["duration_s"], DT)  # the last row of a route counts DT
    e = summarize(run(2) + [mk(5.0, state=OFF)])["episodes"][0]
    self.assertAlmostEqual(e["duration_s"], DT + lcr.GAP)  # a step above GAP counts GAP

  def test_start_min_is_per_route(self):
    rows = run(2, t0=100.0, state=OFF) + run(2, t0=160.0, route="r1") + run(2, t0=500.0, state=OFF, route="r2") + run(2, t0=530.0, route="r2")
    e = summarize(rows)["episodes"]
    self.assertAlmostEqual(e[0]["start_min"], 1.0)
    self.assertAlmostEqual(e[1]["start_min"], 0.5)


class TestBlock(unittest.TestCase):
  def test_side_follows_direction(self):
    left_edge = {"stds": (0.1, 0.9)}
    s = summarize(run(4, direction="left", **left_edge))
    self.assertEqual((s["would_block"], s["episodes"][0]["would_block_s"]), (1, 4 * DT))
    s = summarize(run(4, direction="right", **left_edge))
    self.assertEqual((s["would_block"], s["episodes"][0]["would_block_s"]), (0, 0.0))
    s = summarize(run(4, direction="none", **left_edge))
    self.assertEqual(s["would_block"], 0)

  def test_block_part_of_the_episode_and_at_end(self):
    rows = run(2, stds=(0.1, 0.9)) + run(3, t0=2 * DT)  # the block clears before the episode ends
    e = summarize(rows)["episodes"][0]
    self.assertTrue(e["would_block"])
    self.assertFalse(e["would_block_at_end"])
    self.assertAlmostEqual(e["would_block_s"], 2 * DT)
    rows = run(3) + run(2, t0=3 * DT, stds=(0.1, 0.9))
    self.assertTrue(summarize(rows)["episodes"][0]["would_block_at_end"])

  def test_would_stop_only_counts_completed(self):
    blocked = {"stds": (0.1, 0.9)}
    rows = run(4, **blocked) + [mk(0.2, state=STARTING)]
    s = summarize(rows)
    self.assertEqual((s["completed"], s["would_block"], s["would_stop"]), (1, 1, 1))
    s = summarize(run(4, **blocked) + [mk(0.2, state=OFF)])
    self.assertEqual((s["completed"], s["would_block"], s["would_stop"]), (0, 1, 0))
    s = summarize(run(4) + [mk(0.2, state=STARTING)])
    self.assertEqual((s["completed"], s["would_block"], s["would_stop"]), (1, 0, 0))

  def test_logged_block_is_kept_apart(self):
    self.assertEqual(summarize(run(3, left_block=True))["logged_block"], 1)
    self.assertEqual(summarize(run(3, right_block=True))["logged_block"], 0)  # wrong side for a left lane change
    s = summarize(run(3, direction="right", right_block=True))
    self.assertEqual((s["logged_block"], s["would_block"]), (1, 0))


class TestNudge(unittest.TestCase):
  def test_torque_sign(self):
    for direction, torque, want in [("left", 1.0, True), ("left", -1.0, False), ("right", -1.0, True), ("right", 1.0, False),
                                    ("left", 0.0, False), ("none", 1.0, False)]:
      e = summarize(run(3, direction=direction, pressed=True, torque=torque))["episodes"][0]
      self.assertEqual(e["nudged"], want, (direction, torque))
    self.assertFalse(summarize(run(3, direction="left", pressed=False, torque=5.0))["episodes"][0]["nudged"])

  def test_nudged_into_block_needs_both_in_the_same_frame(self):
    rows = run(2, stds=(0.1, 0.9)) + run(2, t0=2 * DT, pressed=True, torque=1.0)
    e = summarize(rows)["episodes"][0]
    self.assertTrue(e["nudged"] and e["would_block"])
    self.assertFalse(e["nudged_into_block"])
    rows = run(2, stds=(0.1, 0.9)) + run(2, t0=2 * DT, stds=(0.1, 0.9), pressed=True, torque=1.0)
    s = summarize(rows)
    self.assertTrue(s["episodes"][0]["nudged_into_block"])
    self.assertEqual(s["nudged_into_block"], 1)


class TestController(unittest.TestCase):
  def test_inputs_reach_the_controller(self):
    made = []

    def factory():
      made.append(FakeRelc())
      return made[-1]

    rows = [mk(0.0, state=OFF, stds=(0.2, 0.3), probs=(0.1, 0.2, 0.3, 0.4), edge_y=(-2.0, 1.5), mph=40.0), mk(DT, edge_y=None)]
    lcr.summarize(rows, factory)
    self.assertEqual(len(made), 1)
    (stds, probs, v, edges), (_, _, _, no_edges) = made[0].calls
    self.assertEqual((stds, probs), ((0.2, 0.3), (0.1, 0.2, 0.3, 0.4)))
    self.assertAlmostEqual(v, 40.0 / lcr.MPH)
    self.assertEqual([e.y for e in edges], [[-2.0], [1.5]])
    self.assertIsNone(no_edges)

  def test_controller_restarts_on_gap_and_route(self):
    summarize(run(5))
    self.assertEqual(FakeRelc.made, 1)
    summarize(run(3) + run(3, t0=1.0))
    self.assertEqual(FakeRelc.made, 2)
    summarize(run(3, route="r1") + run(3, route="r2"))
    self.assertEqual(FakeRelc.made, 2)

  def test_make_relc_forces_it_on_without_touching_params(self):
    reads = []

    class Params:
      def get_bool(self, key):
        reads.append(key)
        return False  # the real default: the block is off

    class Controller:
      def __init__(self):
        self.params = relc.Params()  # looked up at call time, as the shipped module does
        self.enabled = self.params.get_bool("RoadEdgeLaneChangeEnabled")

    relc = types.ModuleType(lcr.RELC_MODULE)
    relc.Params, relc.RoadEdgeLaneChangeController = Params, Controller
    with mock.patch.dict(sys.modules, {lcr.RELC_MODULE: relc}):
      c = lcr.make_relc()
    self.assertTrue(c.enabled)
    self.assertIsInstance(c.params, lcr._ParamsOn)
    self.assertTrue(c.params.get_bool("RoadEdgeLaneChangeEnabled"))
    self.assertEqual(reads, [])
    self.assertIs(relc.Params, Params)  # restored

  def test_real_relc_if_the_tree_is_built(self):
    try:
      importlib.import_module(lcr.RELC_MODULE)
    except Exception:
      self.skipTest("openpilot is not importable here")
    # left edge 0.5 m inside the lane line, no lane line on that side, for over 1 s at 50 mph: the shipped controller blocks left only
    rows = [mk(i * DT, stds=(0.0, 0.9), probs=(0.0, 0.8, 0.8, 0.8), edge_y=(-2.0, 1.5)) for i in range(40)]
    s = lcr.summarize(rows)
    e = s["episodes"][0]
    self.assertTrue(e["would_block"] and e["would_block_at_end"])
    self.assertLess(e["would_block_s"], 40 * DT)  # the reaction timer: not blocked from the first frame
    s = lcr.summarize([r._replace(direction="right") for r in rows])
    self.assertFalse(s["would_block"])


class FakeMsg:
  def __init__(self, which, t, **kw):
    self._which = which
    self.logMonoTime = int(t * 1e9)
    setattr(self, which, SimpleNamespace(**kw))

  def which(self):
    return self._which


def car(t, v=20.0, pressed=False, torque=0.0):
  return FakeMsg("carState", t, vEgo=v, steeringPressed=pressed, steeringTorque=torque)


class CapnpList(list):
  # capnp list readers take an index but not a slice
  def __getitem__(self, i):
    if not isinstance(i, int):
      raise TypeError("an integer is required")
    return super().__getitem__(i)


def model(t, state=PRE, direction="left", stds=(0.1, 0.2), probs=(0.1, 0.2, 0.3, 0.4, 0.5), edges=((-2.0,), (1.5,))):
  return FakeMsg("modelV2", t, meta=SimpleNamespace(laneChangeState=state, laneChangeDirection=direction), roadEdgeStds=CapnpList(stds),
                 laneLineProbs=CapnpList(probs), roadEdges=CapnpList(SimpleNamespace(y=CapnpList(y)) for y in edges))


class TestReadSeg(unittest.TestCase):
  def read(self, msgs):
    reader = types.ModuleType("openpilot.tools.lib.logreader")
    reader.LogReader = lambda fn: iter(msgs)
    with mock.patch.dict(sys.modules, {"openpilot.tools.lib.logreader": reader}):
      return lcr.read_seg("rlog.zst", "r1")

  def test_rows(self):
    sp = FakeMsg("modelDataV2SP", 0.9, leftLaneChangeEdgeBlock=False, rightLaneChangeEdgeBlock=True)
    rows = self.read([model(0.8), car(1.0, v=10.0, pressed=True, torque=-2.0), sp, model(1.05, state=STARTING, direction="right")])
    self.assertEqual(len(rows), 1)  # no carState yet for the first model frame
    r = rows[0]
    self.assertEqual((r.route, r.state, r.direction), ("r1", STARTING, "right"))
    self.assertAlmostEqual(r.t, 1.05)
    self.assertAlmostEqual(r.mph, 10.0 * lcr.MPH)
    self.assertEqual((r.edge_stds, r.lane_probs, r.edge_y), ((0.1, 0.2), (0.1, 0.2, 0.3, 0.4), (-2.0, 1.5)))
    self.assertEqual((r.left_block, r.right_block, r.pressed, r.torque), (False, True, True, -2.0))

  def test_missing_edges_and_short_lists(self):
    rows = self.read([car(0.0), model(0.05, edges=()), model(0.1, edges=((), (1.5,))), model(0.15, stds=(0.1,)), model(0.2, probs=(0.1, 0.2))])
    self.assertEqual([r.edge_y for r in rows], [None, None])

  def test_log_error_gives_the_rows_so_far(self):
    def broken(fn):
      yield car(0.0)
      yield model(0.05)
      raise OSError("truncated")

    reader = types.ModuleType("openpilot.tools.lib.logreader")
    reader.LogReader = broken
    with mock.patch.dict(sys.modules, {"openpilot.tools.lib.logreader": reader}):
      self.assertEqual(len(lcr.read_seg("rlog.zst", "r1")), 1)


class TestReport(unittest.TestCase):
  def test_format_report(self):
    lines = lcr.format_report(summarize(run(4, stds=(0.1, 0.9)) + [mk(0.2, state=STARTING)]))
    self.assertTrue(all(isinstance(x, str) for x in lines))
    self.assertIn("attempts", lines[0])
    self.assertTrue(any("would block yes" in x and "left" in x for x in lines))
    self.assertEqual(len(lcr.format_report(summarize([]))), 6)

  def test_docs_and_prepush(self):
    self.assertIn("tools/ody/tests", (ROOT / "tools/ody/prepush.sh").read_text())
    self.assertIn("drive_report/lane_change_report.py", (ROOT / "tools/ody/README.md").read_text())


if __name__ == "__main__":
  unittest.main()
