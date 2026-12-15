from collections import Counter
import copy
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import warnings

from planner_bench import (apply_overlay, checked_revision, compare_reports, decode_log, fork_input_coverage, fork_replay_params,
                           load_overlay, require_inputs, samples_for, SCHEMA, sha256)
from scenarios import run_cases, SCENARIOS, summarize


def message(name, value=None, valid=True, time=0):
  return SimpleNamespace(which=lambda: name, valid=valid, logMonoTime=time, **{name: value})


def model(time, frame=1, accel=0.1):
  return message("modelV2", time=time, value=SimpleNamespace(
    frameId=frame, frameIdExtra=frame, timestampEof=time,
    action=SimpleNamespace(desiredAcceleration=accel), position=SimpleNamespace(x=[0.0], t=[0.0]),
    velocity=SimpleNamespace(x=[0.0]), acceleration=SimpleNamespace(x=[0.0]), orientationRate=SimpleNamespace(z=[0.0])))


def plan(time, accel=0.1, valid=True):
  return message("longitudinalPlan", SimpleNamespace(modelMonoTime=time, aTarget=accel, shouldStop=False, longitudinalPlanSource="cruise"), valid)


def fake_report(samples):
  return {"schema": SCHEMA, "kind": "open_loop", "variant": "fork", "revision": "revision", "fingerprint": "test",
          "rlog_sha256": "input", "override_params": {}, "model_overlay": None, "samples": samples}


class PlannerBenchTests(unittest.TestCase):
  def test_corrupt_log_prefix_is_rejected_for_input_and_overlay(self):
    events = [model(10)]

    def corrupted_reader(_):
      yield from events
      warnings.warn("Corrupted events detected", RuntimeWarning, stacklevel=1)

    with self.assertRaisesRegex(ValueError, "input recording contains corrupted events"):
      decode_log(b"prefix then invalid event", corrupted_reader, "input recording")
    manifest = {"rlog_sha256": "reference", "overlay_sha256": sha256(b"events"), "model_revision": "a" * 40,
                "overlay_status": "complete"}
    path = SimpleNamespace(read_bytes=lambda: b"events",
                           with_name=lambda _: SimpleNamespace(read_text=lambda **kw: json.dumps(manifest)))
    with self.assertRaisesRegex(ValueError, "model overlay contains corrupted events"):
      load_overlay(events, path, "reference", corrupted_reader)

  def test_revision_rejects_wrong_venv_and_dirty_git(self):
    checkout = Path.cwd().resolve()
    with patch("planner_bench.subprocess.check_output") as git:
      with self.assertRaisesRegex(ValueError, "current checkout's .venv"):
        checked_revision(checkout, checkout / "another-venv")
      git.assert_not_called()
      git.return_value = " M opendbc_repo\n"
      with self.assertRaisesRegex(ValueError, "tracked changes"):
        checked_revision(checkout, checkout / ".venv")
      self.assertIn("--ignore-submodules=untracked", git.call_args.args[0])

  def test_revision_requires_initialized_exact_submodules(self):
    checkout = Path.cwd().resolve()
    with patch("planner_bench.subprocess.check_output", side_effect=["", "-aaaaaaaa opendbc_repo\n"]):
      with self.assertRaisesRegex(ValueError, "initialized at their recorded revisions"):
        checked_revision(checkout, checkout / ".venv")
    revision = "a" * 40
    with patch("planner_bench.subprocess.check_output", side_effect=["", " aaaaaaaa opendbc_repo\n", revision + "\n"]):
      self.assertEqual(checked_revision(checkout, checkout / ".venv"), revision)

  def test_fork_topics_report_absence_and_fail_for_enabled_consumers(self):
    coverage = Counter(carStateSP=1, selfdriveStateSP=1)
    self.assertEqual(fork_input_coverage(coverage, {}, "gpsLocation", None), ["liveMapDataSP", "gpsLocation"])
    self.assertEqual(fork_input_coverage(coverage, {}, "gpsLocation", "car_state_only"), ["liveMapDataSP", "gpsLocation"])
    with self.assertRaisesRegex(ValueError, "gpsLocation, liveMapDataSP"):
      fork_input_coverage(coverage, {}, "gpsLocation", "combined")
    with self.assertRaisesRegex(ValueError, "live parameters"):
      fork_input_coverage(coverage, {"SmartCruiseControlMap": True}, "gpsLocation", None)

  def test_repeat_and_detect_perturbation(self):
    events = [model(100_000_000), model(200_000_000)]
    baseline = fake_report(samples_for(events, [plan(100_000_000), plan(200_000_000)]))
    comparison = fake_report(samples_for(events, [plan(100_000_000), plan(200_000_000, accel=0.3)]))
    repeat = compare_reports(baseline, baseline)
    perturbed = compare_reports(baseline, comparison)
    self.assertEqual(repeat["max_abs_accel_delta_mps2"], 0)
    self.assertAlmostEqual(perturbed["max_abs_accel_delta_mps2"], 0.2)
    self.assertAlmostEqual(perturbed["max_abs_jerk_delta_mps3"], 2)

  def test_refuse_missing_inputs_and_unmatched_frames(self):
    events = [model(1), model(2)]
    with self.assertRaisesRegex(ValueError, "missing valid replay inputs"):
      require_inputs(events)
    with self.assertRaisesRegex(ValueError, "timestamps do not match"):
      samples_for(events, [plan(1)])
    with self.assertRaisesRegex(ValueError, "insufficient valid"):
      samples_for(events, [plan(1), plan(2, valid=False)])
    baseline = fake_report(samples_for(events, [plan(1), plan(2)]))
    wrong = copy.deepcopy(baseline)
    wrong["samples"][1]["model_time_ns"] = 3
    with self.assertRaisesRegex(ValueError, "frame identity"):
      compare_reports(baseline, wrong)
    wrong["rlog_sha256"] = "other"
    with self.assertRaisesRegex(ValueError, "rlog_sha256"):
      compare_reports(baseline, wrong)

  def test_dec_uses_configuration_not_activity(self):
    plan_sp = message("longitudinalPlanSP", SimpleNamespace(dec=SimpleNamespace(enabled=True, active=False)))
    self.assertEqual(fork_replay_params([plan_sp], None), {"DynamicExperimentalControl": True})
    self.assertEqual(fork_replay_params([plan_sp], "off"), {"DynamicExperimentalControl": False})
    with self.assertRaisesRegex(ValueError, "DEC configuration"):
      fork_replay_params([], None)

  def test_overlay_matches_every_model_identity(self):
    events = [model(10), message("carState"), model(20, frame=2)]
    candidate = [model(10, accel=0.5), model(20, frame=2)]
    self.assertEqual(apply_overlay(events, candidate)[0].modelV2.action.desiredAcceleration, 0.5)
    with self.assertRaisesRegex(ValueError, "does not match every original"):
      apply_overlay(events, [model(10), model(20, frame=3)])
    with self.assertRaisesRegex(ValueError, "does not match every original"):
      apply_overlay(events, candidate[:1])

  def test_overlay_provenance(self):
    events = [model(10)]
    manifest = {"rlog_sha256": "reference", "overlay_sha256": sha256(b"events"), "model_revision": "a" * 40,
                "overlay_status": "complete"}
    path = SimpleNamespace(read_bytes=lambda: b"events",
                           with_name=lambda _: SimpleNamespace(read_text=lambda **kw: json.dumps(manifest)))
    self.assertEqual(load_overlay(events, path, "reference", lambda _: events)[1]["model_revision"], "a" * 40)
    manifest["overlay_status"] = "partial"
    with self.assertRaisesRegex(ValueError, "coverage"):
      load_overlay(events, path, "reference", lambda _: events)

  def test_native_maneuver_adapter_and_cut_in_metrics(self):
    cut_in = next(case for case in SCENARIOS if case.name == "lead_cut_in")
    trace = [[0, 0, 20, 18, 12, 0, 20], [4, 68, 78, 16, 12, -2, 10], [5, 82, 92, 14, 12, -2, 10]]
    metrics = summarize(cut_in, trace)
    self.assertEqual(metrics["minimum_detected_lead_gap_m"], 10)
    self.assertAlmostEqual(metrics["minimum_constant_velocity_ttc_s"], 2.5)
    self.assertEqual(metrics["peak_deceleration_mps2"], 2)

    class FakeManeuver:
      def __init__(self, title, duration, **inputs):
        assert (title, duration) == (cut_in.name, cut_in.duration)
        assert inputs["prob_lead_values"] == (0, 0, 1, 1)

      def evaluate(self):
        return True, trace

    self.assertEqual(run_cases(FakeManeuver, [cut_in])[0]["metrics"], metrics)


if __name__ == "__main__":
  unittest.main()
