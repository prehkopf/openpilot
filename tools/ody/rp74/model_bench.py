#!/usr/bin/env python3
"""Offline modeld comparisons for RP-74, without the upstream CI upload entry point.

Use the Python environment of each built PC checkout to run this script against
the same local rlog, narrow HEVC and wide HEVC. The `fixture-urls` command prints
the pinned public CI inputs. For each checkout, run:

  <checkout>/.venv/bin/python <harness>/tools/ody/rp74/model_bench.py run \\
    --checkout <checkout> --revision <full-sha> --fixture <files> --output <new-dir>

Compare the output manifest.json files with `compare`, using `--repeat` for a
same-revision check. A planner overlay is complete only when replay covers every
original modelV2 event.
"""

import argparse
import hashlib
import importlib
import json
import math
import os
import subprocess
import sys
import warnings
from pathlib import Path

CI_ROUTE = "98395b7c5b27882e/0000002b--2686b5a2d0/1"
CI_BASE_URL = "https://commadataci.blob.core.windows.net/openpilotci/"
INPUT_FILES = ("rlog.zst", "fcamera.hevc", "ecamera.hevc")
CAMERAS = {
  "narrowRoadCameraState": "narrowRoadEncodeIdx",
  "wideRoadCameraState": "wideRoadEncodeIdx",
}
LAYOUT_VERSION = 2
LEAD_FIELDS = ("x", "y", "v", "a")


def file_digest(path):
  with Path(path).open("rb") as stream:
    return hashlib.file_digest(stream, "sha256").hexdigest()


def git_output(checkout, *args):
  return subprocess.check_output(["git", "-C", str(checkout), *args], text=True).strip()


def read_recording(path, log_reader):
  with warnings.catch_warnings():
    warnings.filterwarnings("error", message="^Corrupted events detected$", category=RuntimeWarning)
    try:
      return list(log_reader(str(path), only_union_types=True))
    except RuntimeWarning as exc:
      raise ValueError(f"recording contains corrupt events: {path}") from exc


class HashedFrames:
  """Hash the decoded NV12 frames actually supplied to the replay API."""

  def __init__(self, reader):
    self.reader = reader
    self.w, self.h, self.pix_fmt = reader.w, reader.h, reader.pix_fmt
    self.hashes = {}

  def get(self, frame_id):
    if not 0 <= frame_id < self.reader.frame_count:
      raise ValueError(f"camera index {frame_id} lies outside the supplied video")
    image = self.reader.get(frame_id)
    digest = hashlib.sha256(image.tobytes()).hexdigest()
    if self.hashes.setdefault(frame_id, digest) != digest:
      raise ValueError(f"camera index {frame_id} decoded to different bytes within one replay")
    return image

  def evidence(self):
    return {
      "width": self.w, "height": self.h, "pixel_format": self.pix_fmt,
      "frames": {str(frame_id): digest for frame_id, digest in sorted(self.hashes.items())},
    }


def prepare_replay(events, limit):
  """Select the first N road frames per camera and preserve their encode maps."""

  events = sorted(events, key=lambda event: int(event.logMonoTime))
  encoded_by_frame = {service: {} for service in CAMERAS.values()}
  for event in events:
    service = event.which()
    if service in encoded_by_frame:
      idx = getattr(event, service)
      if idx.frameId in encoded_by_frame[service]:
        raise ValueError(f"{service} repeats frame {idx.frameId}")
      encoded_by_frame[service][idx.frameId] = int(idx.segmentId)

  selected = {}
  originals = {}
  for camera, index_service in CAMERAS.items():
    messages = [event for event in events if event.which() == camera][:limit]
    if len(messages) != limit:
      raise ValueError(f"need {limit} {camera} events, found {len(messages)}")
    selected[camera] = {int(event.logMonoTime) for event in messages}
    originals[camera] = {}
    timestamps = set()
    for event in messages:
      frame = getattr(event, camera)
      encoded = encoded_by_frame[index_service].get(int(frame.frameId))
      timestamp = int(frame.timestampEof)
      if encoded is None or encoded in originals[camera] or timestamp <= 0 or timestamp in timestamps:
        raise ValueError(f"{camera} lacks a unique encode index and timestamp for frame {frame.frameId}")
      originals[camera][encoded] = (int(frame.frameId), timestamp)
      timestamps.add(timestamp)
    if len(selected[camera]) != limit:
      raise ValueError(f"{camera} has non-unique event times")

  cutoff = max(max(times) for times in selected.values())
  keep_anywhere = {*CAMERAS.values(), "carParams", "can"}
  subset = [event for event in events if (
    int(event.logMonoTime) in selected[event.which()] if event.which() in CAMERAS else
    event.which() in keep_anywhere or int(event.logMonoTime) <= cutoff
  )]
  for service in ("extrinsicsCalibration", "deviceState", "carParams"):
    if all(event.which() != service for event in subset):
      raise ValueError(f"{service} is missing from the replay inputs")
  return subset, originals


def event_key(model):
  return int(model.frameId), int(model.frameIdExtra), int(model.timestampEof)


def collect_model_frames(replayed, originals):
  """Undo upstream's encode-index remap before matching recorded frame IDs."""

  narrow, wide = (originals[camera] for camera in CAMERAS)
  frames = {}
  for event in replayed:
    if event.which() != "modelV2":
      continue
    main_idx, extra_idx, eof = event_key(event.modelV2)
    main, extra = narrow.get(main_idx), wide.get(extra_idx)
    if main is None or extra is None or main[1] != eof:
      raise ValueError(f"modelV2 uses unmatched road frame identities {main_idx}/{extra_idx} at {eof}")
    key = (main[0], extra[0], eof)
    if key in frames or (frames and eof <= next(reversed(frames))[2]):
      raise ValueError(f"modelV2 repeats or misorders frame identity {key}")
    frames[key] = event
  if not frames or not any(event.valid for event in frames.values()):
    raise ValueError("replay produced no valid modelV2 frames")
  return frames


def finite(value):
  if not isinstance(value, (float, int)) or isinstance(value, bool) or not math.isfinite(value):
    raise ValueError("a valid modelV2 event has a missing or non-finite metric")
  return float(value)


def model_observation(key, event):
  row = {"identity": list(key), "valid": bool(event.valid)}
  if not event.valid:
    return row
  action = event.modelV2.action
  leads = []
  for lead in event.modelV2.leadsV3:
    times = [finite(t) for t in lead.t]
    vectors = {field: [finite(value) for value in getattr(lead, field)] for field in LEAD_FIELDS}
    probability = finite(lead.prob)
    if not times or any(len(values) != len(times) for values in vectors.values()) or not 0 <= probability <= 1:
      raise ValueError(f"modelV2 frame {key} has malformed lead observations")
    leads.append({"probability": probability, "probability_time_s": finite(lead.probTime), "times_s": times, **vectors})
  if not leads:
    raise ValueError(f"modelV2 frame {key} has no lead observations")
  return row | {"desired_acceleration_mps2": finite(action.desiredAcceleration),
                "desired_curvature_inv_m": finite(action.desiredCurvature),
                "should_stop": bool(action.shouldStop), "leads": leads}


def planner_overlay(recorded, replayed):
  original_events = {}
  original_times = set()
  for event in recorded:
    if event.which() == "modelV2":
      key = event_key(event.modelV2)
      time = int(event.logMonoTime)
      if key in original_events or time in original_times or time <= 0:
        return "unavailable", [], "recorded modelV2 identities or times are ambiguous"
      original_events[key] = time
      original_times.add(time)
  results = []
  for key, time in sorted(original_events.items(), key=lambda item: item[1]):
    if key not in replayed:
      continue
    replacement = replayed[key].as_builder()
    replacement.logMonoTime = time
    replacement.modelV2.frameId, replacement.modelV2.frameIdExtra = key[:2]
    results.append(replacement.as_reader())
  if not results:
    return "unavailable", [], "no replayed modelV2 event matches the original log"
  if len(results) != len(original_events):
    return "partial", results, f"matched {len(results)} of {len(original_events)} original modelV2 events"
  return "complete", results, None


def run_model(args):
  checkout, fixture, output = args.checkout.resolve(), args.fixture.resolve(), args.output.resolve()
  if output.exists() or not output.parent.is_dir():
    raise ValueError("output must be a new directory under an existing directory")
  if Path(git_output(checkout, "rev-parse", "--show-toplevel")).resolve() != checkout:
    raise ValueError("--checkout must be the source checkout root")
  venv = checkout / ".venv"
  if venv.is_symlink() or Path(sys.prefix).resolve() != venv:
    raise ValueError("use the requested checkout's own .venv/bin/python")
  revision = git_output(checkout, "rev-parse", "HEAD")
  if args.revision != revision:
    raise ValueError(f"expected exact source revision {args.revision}, found {revision}")
  if git_output(checkout, "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=none"):
    raise ValueError("model replay requires clean tracked sources and matching submodules")
  submodules = git_output(checkout, "submodule", "status", "--recursive").splitlines()
  if not submodules or any(line.lstrip().startswith(("-", "+", "U")) for line in submodules):
    raise ValueError("model replay requires all recursive submodules at their pinned revisions")

  paths = [fixture / filename for filename in INPUT_FILES]
  hashes = {path.name: file_digest(path) for path in paths}

  os.chdir(checkout)
  sys.path.insert(0, str(checkout))
  os.environ["PYTHONPATH"] = str(checkout)
  from openpilot.common.hardware import PC
  from openpilot.common.params import Params
  from openpilot.cereal import messaging
  from opendbc.car.structs import car
  if not PC:
    raise ValueError("this benchmark runs only in a built PC checkout")
  replay = importlib.import_module("openpilot.selfdrive.test.process_replay.process_replay")
  if not Path(replay.__file__).resolve().is_relative_to(checkout):
    raise ValueError("native replay was imported from outside the requested source checkout")
  from openpilot.tools.lib.framereader import FrameReader
  from openpilot.tools.lib.logreader import LogReader, save_log

  events = read_recording(paths[0], LogReader)
  subset, originals = prepare_replay(events, args.frames)
  camera_inputs = {camera: HashedFrames(FrameReader(str(path), pix_fmt="nv12", hwaccel="none"))
                   for camera, path in zip(CAMERAS, paths[1:], strict=True)}
  fingerprint = next(event.carParams.carFingerprint for event in subset if event.which() == "carParams")
  config = replay.get_process_config("modeld")
  initialize = config.init_callback
  effective_car = {}

  def record_model_car_params(*callback_args):
    initialize(*callback_args)
    payload = Params().get("CarParams")
    if not payload:
      raise ValueError("model replay did not initialize CarParams")
    effective = messaging.log_from_bytes(payload, car.CarParams)
    if effective.carFingerprint != fingerprint:
      raise ValueError("effective model car fingerprint differs from the recording")
    effective_car["longitudinal_actuator_delay_s"] = finite(effective.longitudinalActuatorDelay)

  config.init_callback = record_model_car_params
  replayed = replay.replay_process(config, subset,
                                   frs=camera_inputs, fingerprint=fingerprint, disable_progress=True)
  if not effective_car:
    raise ValueError("model replay did not report its effective car parameters")
  model_frames = collect_model_frames(replayed, originals)
  rows = [model_observation(key, event) for key, event in model_frames.items()]
  evidence = {key: reader.evidence() for key, reader in camera_inputs.items()}
  if not all(stream["frames"] for stream in evidence.values()):
    raise ValueError("replay did not use frames from both road video streams")
  if hashes != {path.name: file_digest(path) for path in paths}:
    raise ValueError("input files changed during replay")
  status, overlay, reason = planner_overlay(events, model_frames)

  manifest = {
    "format": LAYOUT_VERSION, "model_revision": revision, "car_fingerprint": fingerprint, "effective_car": effective_car,
    "rlog_sha256": hashes[INPUT_FILES[0]], "input_sha256": hashes, "requested_frames_per_camera": args.frames,
    "decoded_frames": evidence, "frames": rows, "overlay_status": status, "overlay_reason": reason, "overlay_sha256": None,
  }
  output.mkdir()
  if overlay:
    overlay_path = output / "planner-overlay.zst"
    save_log(str(overlay_path), overlay)
    manifest["overlay_sha256"] = file_digest(overlay_path)
  with (output / "manifest.json").open("x", encoding="utf-8") as stream:
    json.dump(manifest, stream, indent=2, allow_nan=False)
    stream.write("\n")
  print(f"{len(model_frames)} modelV2 frames. Planner overlay {status}. See {output / 'manifest.json'}")


def compare_manifests(left, right):
  for key in ("format", "rlog_sha256", "input_sha256", "requested_frames_per_camera", "car_fingerprint",
              "effective_car", "decoded_frames"):
    if left[key] != right[key]:
      raise ValueError(f"model replays differ in {key}")
  if left["format"] != LAYOUT_VERSION:
    raise ValueError("unsupported model replay manifest format")
  if not left["frames"] or [row["identity"] for row in left["frames"]] != [row["identity"] for row in right["frames"]]:
    raise ValueError("model output frame identities or order differ")

  deltas = {"desired_acceleration_mps2": 0., "desired_curvature_inv_m": 0., "lead_probability": 0.,
            **{f"lead_{field}": 0. for field in LEAD_FIELDS}}
  valid_pairs = validity_changes = stop_changes = 0
  for old, new in zip(left["frames"], right["frames"], strict=True):
    validity_changes += old["valid"] != new["valid"]
    if not (old["valid"] and new["valid"]):
      continue
    valid_pairs += 1
    stop_changes += old["should_stop"] != new["should_stop"]
    for metric in ("desired_acceleration_mps2", "desired_curvature_inv_m"):
      deltas[metric] = max(deltas[metric], abs(finite(old[metric]) - finite(new[metric])))
    if not old["leads"] or len(old["leads"]) != len(new["leads"]):
      raise ValueError(f"different lead counts at frame {old['identity']}")
    for old_lead, new_lead in zip(old["leads"], new["leads"], strict=True):
      if old_lead["times_s"] != new_lead["times_s"] or old_lead["probability_time_s"] != new_lead["probability_time_s"]:
        raise ValueError(f"different lead time grids at frame {old['identity']}")
      deltas["lead_probability"] = max(deltas["lead_probability"], abs(finite(old_lead["probability"]) - finite(new_lead["probability"])))
      for field in LEAD_FIELDS:
        delta = max(abs(finite(a) - finite(b)) for a, b in zip(old_lead[field], new_lead[field], strict=True))
        deltas[f"lead_{field}"] = max(deltas[f"lead_{field}"], delta)
  if not valid_pairs:
    raise ValueError("no frame is valid in both replays")
  return {"frame_pairs": len(left["frames"]), "valid_pairs": valid_pairs, "validity_changes": validity_changes,
          "stop_changes_on_valid_pairs": stop_changes, "max_abs_deltas_on_valid_pairs": deltas}


def main(argv=None):
  parser = argparse.ArgumentParser(description=__doc__)
  commands = parser.add_subparsers(dest="command", required=True)
  commands.add_parser("fixture-urls", help="print the exact public CI fixture URLs")
  run = commands.add_parser("run", help="replay modeld in an already-built PC checkout")
  run.add_argument("--checkout", type=Path, required=True)
  run.add_argument("--revision", required=True, help="expected full SHA of the checkout")
  run.add_argument("--fixture", type=Path, required=True, help="local directory with rlog.zst, fcamera.hevc and ecamera.hevc")
  run.add_argument("--output", type=Path, required=True, help="new directory for result artifacts")
  run.add_argument("--frames", type=int, default=60)
  compare = commands.add_parser("compare", help="compare two completed manifest.json files")
  compare.add_argument("left", type=Path)
  compare.add_argument("right", type=Path)
  compare.add_argument("--repeat", action="store_true", help="require the same revision and stop, validity and continuous results within tolerance")
  compare.add_argument("--tolerance", type=float, default=1e-6, help="absolute tolerance for a same-revision repeat")
  args = parser.parse_args(argv)

  try:
    if args.command == "fixture-urls":
      for filename in INPUT_FILES:
        print(f"{CI_BASE_URL}{CI_ROUTE}/{filename}")
    elif args.command == "run":
      if not 2 <= args.frames <= 1200:
        raise ValueError("--frames must be from 2 through 1200")
      run_model(args)
    else:
      left, right = (json.loads(path.read_text(encoding="utf-8")) for path in (args.left, args.right))
      if args.repeat and (left["model_revision"] != right["model_revision"] or not math.isfinite(args.tolerance) or args.tolerance < 0):
        raise ValueError("--repeat requires the same revision and a finite nonnegative tolerance")
      report = compare_manifests(left, right)
      print(json.dumps(report, indent=2, allow_nan=False))
      if args.repeat and (report["validity_changes"] or report["stop_changes_on_valid_pairs"] or
                          max(report["max_abs_deltas_on_valid_pairs"].values()) > args.tolerance):
        return 1
  except (OSError, ImportError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
    print(f"Model comparison unavailable: {exc}", file=sys.stderr)
    return 2
  return 0


if __name__ == "__main__":
  sys.exit(main())
