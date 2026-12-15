import contextlib
import io
import json
import tempfile
import unittest
import warnings
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools.ody.rp74 import model_bench as bench


class Event(SimpleNamespace):
  def which(self):
    return self.service

  def as_builder(self):
    return Event(service=self.service, logMonoTime=self.logMonoTime, valid=self.valid,
                 modelV2=SimpleNamespace(**vars(self.modelV2)))

  def as_reader(self):
    return self


def camera_event(camera, frame, clock, eof):
  return Event(service=camera, logMonoTime=clock, **{camera: SimpleNamespace(frameId=frame, timestampEof=eof)})


def encode_event(service, frame, index):
  return Event(service=service, logMonoTime=20_000, **{service: SimpleNamespace(frameId=frame, segmentId=index)})


def model_event(frame, extra, timestamp, clock=15_000, *, valid=True, acceleration=0.25):
  lead = SimpleNamespace(t=[0., 0.5], prob=0.7, probTime=0.0, x=[15., 17.], y=[0., 0.], v=[4., 4.], a=[0., 0.])
  model = SimpleNamespace(frameId=frame, frameIdExtra=extra, timestampEof=timestamp, leadsV3=[lead],
                          action=SimpleNamespace(desiredAcceleration=acceleration, desiredCurvature=0.02, shouldStop=False))
  return Event(service="modelV2", logMonoTime=clock, modelV2=model, valid=valid)


def mock_input():
  return [
    Event(service="deviceState", logMonoTime=5),
    Event(service="extrinsicsCalibration", logMonoTime=6),
    Event(service="carParams", logMonoTime=7),
    camera_event("narrowRoadCameraState", 456, 111, 100),
    camera_event("narrowRoadCameraState", 457, 211, 200),
    camera_event("narrowRoadCameraState", 458, 311, 300),
    camera_event("wideRoadCameraState", 863, 112, 101),
    camera_event("wideRoadCameraState", 864, 212, 201),
    camera_event("wideRoadCameraState", 865, 312, 301),
    encode_event("narrowRoadEncodeIdx", 456, 0),
    encode_event("narrowRoadEncodeIdx", 457, 1),
    encode_event("wideRoadEncodeIdx", 863, 0),
    encode_event("wideRoadEncodeIdx", 864, 1),
  ]


def manifest(acceleration):
  key = (456, 863, 100)
  row = bench.model_observation(key, model_event(*key, acceleration=acceleration))
  return {"format": bench.LAYOUT_VERSION, "model_revision": "test", "rlog_sha256": "aaa", "input_sha256": {"rlog.zst": "aaa"},
          "requested_frames_per_camera": 2, "car_fingerprint": "mock", "effective_car": {"longitudinal_actuator_delay_s": 0.5},
          "decoded_frames": {"road": {"0": "a"}}, "frames": [row]}


class TestModelBench(unittest.TestCase):
  def test_capture_rejects_a_different_checkout_environment(self):
    with tempfile.TemporaryDirectory() as directory:
      checkout = Path(directory).resolve()
      args = SimpleNamespace(checkout=checkout, fixture=checkout, output=checkout / "result")
      with patch.object(bench, "git_output", return_value=str(checkout)):
        with self.assertRaisesRegex(ValueError, "own .venv"):
          bench.run_model(args)

  def test_capture_rejects_a_mispinned_native_dependency(self):
    revision = "a" * 40
    with tempfile.TemporaryDirectory() as directory:
      checkout = Path(directory).resolve()
      args = SimpleNamespace(checkout=checkout, fixture=checkout, output=checkout / "result", revision=revision)
      with (patch.object(bench.sys, "prefix", str(checkout / ".venv")),
            patch.object(bench, "git_output", side_effect=[str(checkout), revision, "", "+abc opendbc_repo"])):
        with self.assertRaisesRegex(ValueError, "pinned revisions"):
          bench.run_model(args)

  def test_reject_corrupt_recording_instead_of_comparing_its_prefix(self):
    def corrupt_reader(_path, **_kwargs):
      yield Event(service="deviceState")
      warnings.warn("Corrupted events detected", RuntimeWarning, stacklevel=1)

    with self.assertRaisesRegex(ValueError, "corrupt events"):
      bench.read_recording(Path("rlog.zst"), corrupt_reader)

  def test_camera_window_maps_encoded_indices_to_original_route_ids(self):
    events = mock_input()
    subset, originals = bench.prepare_replay(events, 2)
    self.assertEqual(originals["narrowRoadCameraState"], {0: (456, 100), 1: (457, 200)})
    self.assertEqual(originals["wideRoadCameraState"], {0: (863, 101), 1: (864, 201)})
    self.assertNotIn(events[5], subset)
    self.assertIn(events[-1], subset)
    frames = bench.collect_model_frames([model_event(0, 0, 100), model_event(1, 1, 200)], originals)
    self.assertEqual(list(frames), [(456, 863, 100), (457, 864, 200)])

  def test_reject_missing_index_and_wrong_output_clock(self):
    events = mock_input()
    with self.assertRaisesRegex(ValueError, "unique encode index"):
      bench.prepare_replay(events[:-1], 2)
    _, originals = bench.prepare_replay(events, 2)
    with self.assertRaisesRegex(ValueError, "unmatched road frame"):
      bench.collect_model_frames([model_event(0, 0, 101)], originals)
    with self.assertRaisesRegex(ValueError, "repeats or misorders"):
      bench.collect_model_frames([model_event(0, 0, 100), model_event(0, 0, 100)], originals)

  def test_overlay_restores_original_ids_and_event_time(self):
    key = (456, 863, 100)
    native = model_event(0, 0, 100)
    original = model_event(*key, clock=1000)
    status, results, reason = bench.planner_overlay([original], {key: native})
    self.assertEqual(status, "complete")
    self.assertIsNone(reason)
    self.assertEqual(bench.event_key(results[0].modelV2), key)
    self.assertEqual(results[0].logMonoTime, 1000)
    self.assertEqual(bench.event_key(native.modelV2), (0, 0, 100))

  def test_overlay_distinguishes_partial_and_ambiguous(self):
    key = (456, 863, 100)
    original = model_event(*key, clock=1000)
    extra = model_event(457, 864, 200, clock=2000)
    self.assertEqual(bench.planner_overlay([original, extra], {key: model_event(0, 0, 100)})[0], "partial")
    self.assertEqual(bench.planner_overlay([original, original], {key: model_event(0, 0, 100)})[0], "unavailable")

  def test_metrics_detect_perturbation_and_fail_closed_on_input_mismatch(self):
    left, right = manifest(0.25), manifest(0.5)
    report = bench.compare_manifests(left, right)
    self.assertEqual(report["valid_pairs"], 1)
    self.assertAlmostEqual(report["max_abs_deltas_on_valid_pairs"]["desired_acceleration_mps2"], 0.25)
    right["decoded_frames"] = {"road": {"0": "b"}}
    with self.assertRaisesRegex(ValueError, "differ in decoded_frames"):
      bench.compare_manifests(left, right)
    right["decoded_frames"] = left["decoded_frames"]
    right["effective_car"] = {"longitudinal_actuator_delay_s": 0.25}
    with self.assertRaisesRegex(ValueError, "differ in effective_car"):
      bench.compare_manifests(left, right)
    right["effective_car"] = left["effective_car"]
    right["frames"][0]["identity"] = [456, 863, 101]
    with self.assertRaisesRegex(ValueError, "frame identities"):
      bench.compare_manifests(left, right)

  def test_reject_missing_lead_samples_and_non_finite_action(self):
    key = (456, 863, 100)
    with self.assertRaisesRegex(ValueError, "non-finite"):
      bench.model_observation(key, model_event(*key, acceleration=float("nan")))
    event = model_event(*key)
    event.modelV2.leadsV3[0].v = []
    with self.assertRaisesRegex(ValueError, "malformed lead observations"):
      bench.model_observation(key, event)

  def test_repeat_cli_success_and_failure(self):
    with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
      left, right = (Path(directory) / f"{side}.json" for side in ("left", "right"))
      left.write_text(json.dumps(manifest(0.25)), encoding="utf-8")
      right.write_text(json.dumps(manifest(0.25)), encoding="utf-8")
      args = ["compare", str(left), str(right), "--repeat"]
      self.assertEqual(bench.main(args), 0)
      right.write_text(json.dumps(manifest(0.5)), encoding="utf-8")
      self.assertEqual(bench.main(args), 1)


if __name__ == "__main__":
  unittest.main()
