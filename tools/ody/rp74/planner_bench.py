"""Compare plannerd offline on identical local recordings.

Run capture from each built checkout with its own Python:
  PYTHONPATH="$PWD" .venv/bin/python /path/to/planner_bench.py capture fork rlog.zst fork.json
  PYTHONPATH="$PWD" .venv/bin/python /path/to/planner_bench.py capture stock rlog.zst stock.json
  python /path/to/planner_bench.py compare fork.json stock.json
Pass --tolerance to enforce a repeat-run tolerance rather than just measure differences.
"""
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import warnings


COMMON_TOPICS = ("modelV2", "carControl", "carState", "controlsState", "vehicleParameters", "radarState", "selfdriveState")
FORK_TOPICS = ("liveMapDataSP", "carStateSP", "selfdriveStateSP")
FORK_BOOL_PARAMS = ("DynamicExperimentalControl", "FirmStops", "OdyGentleSetSpeed",
                    "SmartCruiseControlMap", "SmartCruiseControlVision", "IsMetric", "IsReleaseSpBranch")
FORK_INT_PARAMS = ("SpeedLimitMode", "SpeedLimitPolicy", "SpeedLimitOffsetType", "SpeedLimitValueOffset")
SCHEMA = "rp74-plannerd-v1"


def sha256(data):
  return hashlib.sha256(data).hexdigest()


def decode_log(data, read_log, label):
  if not data:
    raise ValueError(f"{label} is empty")
  with warnings.catch_warnings():
    warnings.filterwarnings("error", message=r"^Corrupted events detected$", category=RuntimeWarning)
    try:
      return list(read_log(data))
    except RuntimeWarning as exc:
      raise ValueError(f"{label} contains corrupted events") from exc


def checkout_revision():
  import openpilot
  from openpilot.common.hardware import PC

  checkout = Path.cwd().resolve()
  if not PC:
    raise ValueError("the benchmark requires a PC build")
  if Path(openpilot.__file__).resolve().parent.parent != checkout:
    raise ValueError("run from a built checkout with its own Python and PYTHONPATH set to that checkout")
  return checked_revision(checkout, Path(sys.prefix))


def checked_revision(checkout, python_prefix):
  # Check the environment directory, not the interpreter symlink, which commonly points outside the venv.
  if python_prefix.resolve() != checkout / ".venv":
    raise ValueError("run the benchmark with the current checkout's .venv")
  git = ["git", "-C", str(checkout)]
  status = subprocess.check_output(
    [*git, "status", "--porcelain=v1", "--untracked-files=no", "--ignore-submodules=untracked"], text=True)
  if status:
    raise ValueError("the checkout or a submodule has tracked changes or a different revision")
  submodules = subprocess.check_output([*git, "submodule", "status", "--recursive"], text=True)
  if any(line[:1] != " " for line in submodules.splitlines() if line):
    raise ValueError("all submodules must be initialized at their recorded revisions")
  return subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()


def fork_input_coverage(coverage, params, gps, assisted_policy):
  # Map SCC reads live tmpfs parameters that are outside the replay input stream.
  if params.get("SmartCruiseControlMap"):
    raise ValueError("map Smart Cruise Control uses live parameters that this benchmark cannot replay")
  required = set()
  if assisted_policy:
    required.add("selfdriveStateSP")
    if assisted_policy != "map_data_only":
      required.add("carStateSP")
    if assisted_policy != "car_state_only":
      required.update(("liveMapDataSP", gps))
  missing = required - coverage.keys()
  if missing:
    raise ValueError(f"speed-limit assist is missing valid replay inputs: {', '.join(sorted(missing))}")
  return [topic for topic in (*FORK_TOPICS, gps) if not coverage[topic]]


def require_inputs(events):
  counts = Counter(event.which() for event in events if event.valid)
  missing = set(COMMON_TOPICS) - counts.keys()
  if missing:
    raise ValueError(f"missing valid replay inputs: {', '.join(sorted(missing))}")
  car_params = next((event.carParams for event in events if event.which() == "carParams"), None)
  if car_params is None or not car_params.carFingerprint:
    raise ValueError("recorded car fingerprint is required")
  if not car_params.openpilotLongitudinalControl:
    raise ValueError("the recording must use openpilot longitudinal control")
  return str(car_params.carFingerprint)


def fork_replay_params(events, dec_override):
  allowed = set(FORK_BOOL_PARAMS) | set(FORK_INT_PARAMS)
  init = next((event.initData for event in events if event.which() == "initData"), None)
  values = {entry.key: bytes(entry.value) for entry in init.params.entries if entry.key in allowed} if init else {}
  params = {}
  for key, val in values.items():
    if key in FORK_BOOL_PARAMS:
      if val not in (b"0", b"1"):
        raise ValueError(f"invalid recorded boolean {key}")
      params[key] = val == b"1"
    else:
      params[key] = int(val)

  if dec_override is not None:
    params["DynamicExperimentalControl"] = dec_override == "on"
    return params
  dec_states = {bool(event.longitudinalPlanSP.dec.enabled) for event in events
                if event.which() == "longitudinalPlanSP" and event.valid}
  if "DynamicExperimentalControl" in params:
    dec_states.add(params["DynamicExperimentalControl"])
  if len(dec_states) != 1:
    raise ValueError("recorded DEC configuration is unavailable or changes; supply --fork-dec for a controlled run")
  params["DynamicExperimentalControl"] = dec_states.pop()
  return params


def model_key(event):
  model = event.modelV2
  return event.logMonoTime, model.frameId, model.frameIdExtra, model.timestampEof


def apply_overlay(events, overlays):
  originals = [event for event in events if event.which() == "modelV2"]
  if any(event.which() != "modelV2" for event in overlays):
    raise ValueError("overlay contains a service other than modelV2")
  replacements = {model_key(event): event for event in overlays}
  if len(replacements) != len(overlays) or len(overlays) != len(originals) or set(replacements) != {model_key(m) for m in originals}:
    raise ValueError("overlay does not match every original model timestamp and frame identity")
  for source in originals:
    replacement = replacements[model_key(source)]
    model = replacement.modelV2
    if replacement.valid != source.valid or not math.isfinite(model.action.desiredAcceleration):
      raise ValueError("overlay changes the validity mask or has a non-finite action")
    pairs = ((model.position.x, source.modelV2.position.x), (model.position.t, source.modelV2.position.t),
             (model.velocity.x, source.modelV2.velocity.x), (model.acceleration.x, source.modelV2.acceleration.x),
             (model.orientationRate.z, source.modelV2.orientationRate.z))
    for data, original in pairs:
      if not data or len(data) != len(original) or not all(math.isfinite(value) for value in data):
        raise ValueError("overlay trajectory schema does not match the input recording")
  return [replacements[model_key(event)] if event.which() == "modelV2" else event for event in events]


def load_overlay(events, path, rlog_hash, read_log):
  data = path.read_bytes()
  overlay_hash = sha256(data)
  manifest = json.loads(path.with_name("manifest.json").read_text(encoding="utf-8"))
  revision = manifest["model_revision"]
  if manifest["overlay_status"] != "complete" or manifest["rlog_sha256"] != rlog_hash or manifest["overlay_sha256"] != overlay_hash:
    raise ValueError("overlay provenance or full recording coverage could not be verified")
  if not re.fullmatch(r"[0-9a-f]{40}", revision):
    raise ValueError("overlay model revision is invalid")
  overlay = decode_log(data, read_log, "model overlay")
  return apply_overlay(events, overlay), {"sha256": overlay_hash, "model_revision": revision}


def samples_for(events, replayed):
  expected = sorted(event.logMonoTime for event in events if event.which() == "modelV2")
  if len(expected) < 2 or expected[0] <= 0 or len(expected) != len(set(expected)):
    raise ValueError("the input requires distinct, nonzero model timestamps")
  rows = []
  for event in replayed:
    if event.which() != "longitudinalPlan":
      continue
    plan = event.longitudinalPlan
    if not math.isfinite(plan.aTarget):
      raise ValueError("planner produced non-finite acceleration")
    rows.append({"model_time_ns": plan.modelMonoTime, "valid": event.valid, "accel_mps2": plan.aTarget,
                 "source": str(plan.longitudinalPlanSource), "stop": plan.shouldStop})
  rows.sort(key=lambda row: row["model_time_ns"])
  if [row["model_time_ns"] for row in rows] != expected:
    raise ValueError("planner output timestamps do not match every input model sample")
  valid_count = sum(row["valid"] for row in rows)
  if valid_count < 2 or valid_count / len(rows) < 0.9:
    raise ValueError(f"insufficient valid planner coverage ({valid_count}/{len(rows)})")
  return rows


def run_capture(args):
  from openpilot.cereal import messaging
  from openpilot.common.params import Params
  from openpilot.selfdrive.test.process_replay.process_replay import get_process_config, replay_process
  from openpilot.tools.lib.logreader import LogReader
  from opendbc.car.structs import car

  revision = checkout_revision()
  data = args.rlog.read_bytes()
  rlog_hash = sha256(data)
  events = decode_log(data, LogReader.from_bytes, "input recording")
  fingerprint = require_inputs(events)
  config = get_process_config("plannerd")
  params = {"AlphaLongitudinalEnabled": True}
  variant = args.variant
  coverage = Counter(event.which() for event in events if event.valid)
  missing_optional_inputs = []
  # Configure the fork's additional topics that its shared upstream replay config omits.
  is_fork = (Path.cwd() / "openpilot/sunnypilot/selfdrive/controls/lib/longitudinal_planner.py").is_file()
  if is_fork != (variant == "fork"):
    raise ValueError(f"checkout does not match the requested {variant} variant")
  if is_fork:
    from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.common import Mode, Policy

    params.update(fork_replay_params(events, args.fork_dec))
    gps = "gpsLocationExternal" if any(event.which() == "ubloxGnss" for event in events) else "gpsLocation"
    config.pubs = list(dict.fromkeys((*config.pubs, *FORK_TOPICS, gps)))
    assisted_policy = (Policy(params.get("SpeedLimitPolicy", Policy.map_data_priority)).name
                       if params.get("SpeedLimitMode") == Mode.assist else None)
    missing_optional_inputs = fork_input_coverage(coverage, params, gps, assisted_policy)

  if not is_fork and args.fork_dec is not None:
    raise ValueError("--fork-dec applies only to fork runs")
  overlay = None
  if args.model_overlay:
    events, overlay = load_overlay(events, args.model_overlay, rlog_hash, LogReader.from_bytes)

  initialize = config.init_callback
  effective_car = {}

  def check_fingerprint(*callback_args):
    initialize(*callback_args)
    replayed_cp = messaging.log_from_bytes(Params().get("CarParams"), car.CarParams)
    if replayed_cp.carFingerprint != fingerprint or not replayed_cp.openpilotLongitudinalControl:
      raise ValueError("replay fingerprint or longitudinal configuration differs from the recording")
    effective_car["longitudinal_actuator_delay_s"] = replayed_cp.longitudinalActuatorDelay
    effective_car["radar_unavailable"] = replayed_cp.radarUnavailable

  config.init_callback = check_fingerprint
  replayed = replay_process(config, events, custom_params=params, disable_progress=True)
  rows = samples_for(events, replayed)
  recorded_modes = Counter(str(event.selfdriveState.experimentalMode) for event in events
                           if is_fork and event.which() == "selfdriveState" and event.valid)
  recorded_dec = Counter(str(event.longitudinalPlanSP.dec.state) for event in events
                         if is_fork and event.which() == "longitudinalPlanSP" and event.valid)
  return {"schema": SCHEMA, "kind": "open_loop", "revision": revision, "variant": variant, "rlog_sha256": rlog_hash,
          "fingerprint": fingerprint, "override_params": params, "recorded_experimental_mode_counts": dict(recorded_modes),
          "recorded_dec_state_counts": dict(recorded_dec), "effective_car": effective_car,
          "model_overlay": overlay, "input_coverage": {topic: coverage[topic] for topic in config.pubs},
          "missing_optional_inputs": missing_optional_inputs, "samples": rows}


def compare_reports(left, right, allow_model_change=False):
  if any(report["schema"] != SCHEMA or report["kind"] != "open_loop" for report in (left, right)):
    raise ValueError("both inputs must be open-loop planner reports")
  for field in ("rlog_sha256", "fingerprint"):
    if left[field] != right[field]:
      raise ValueError(f"reports differ in {field}")
  if left["model_overlay"] != right["model_overlay"] and not allow_model_change:
    raise ValueError("reports differ by model; use --vary-model for an intentional model comparison")
  if left["variant"] == right["variant"] and left["override_params"] != right["override_params"]:
    raise ValueError("same-variant reports must use the same replay settings")
  rows = list(zip(left["samples"], right["samples"], strict=True))
  identities = [a["model_time_ns"] for a, _ in rows]
  if (len(identities) != len(set(identities)) or identities != sorted(identities)
      or any(a["model_time_ns"] != b["model_time_ns"] or a["valid"] != b["valid"] for a, b in rows)):
    raise ValueError("report frame identity or validity mask mismatch")
  valid = [(a, b) for a, b in rows if a["valid"]]
  if len(valid) < 2 or len(valid) / len(rows) < 0.9:
    raise ValueError("insufficient valid paired samples")
  accel = []
  jerk = []
  for a, b in valid:
    accel.append(b["accel_mps2"] - a["accel_mps2"])
  for (a, b), (c, d) in zip(rows, rows[1:], strict=False):
    if a["valid"] and c["valid"]:
      dt = (c["model_time_ns"] - a["model_time_ns"]) * 1e-9
      jerk.append(((d["accel_mps2"] - b["accel_mps2"]) - (c["accel_mps2"] - a["accel_mps2"])) / dt)
  if not all(map(math.isfinite, (*accel, *jerk))):
    raise ValueError("reports contain a non-finite paired delta")
  return {"kind": "open_loop", "left_revision": left["revision"], "right_revision": right["revision"],
          "rlog_sha256": left["rlog_sha256"], "paired_valid_samples": len(valid), "total_samples": len(rows),
          "max_abs_accel_delta_mps2": max(map(abs, accel)), "max_abs_jerk_delta_mps3": max(map(abs, jerk), default=None),
          "different_source_count": sum(a["source"] != b["source"] for a, b in valid),
          "different_stop_count": sum(a["stop"] != b["stop"] for a, b in valid)}


def main():
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  commands = parser.add_subparsers(dest="command", required=True)
  capture = commands.add_parser("capture", help="replay a local rlog in the current built checkout")
  capture.add_argument("variant", choices=("fork", "stock"))
  capture.add_argument("rlog", type=Path)
  capture.add_argument("output", type=Path)
  capture.add_argument("--fork-dec", choices=("on", "off"))
  capture.add_argument("--model-overlay", type=Path)
  compare = commands.add_parser("compare", help="compare matched open-loop captures")
  compare.add_argument("left", type=Path)
  compare.add_argument("right", type=Path)
  compare.add_argument("--vary-model", action="store_true")
  compare.add_argument("--tolerance", type=float, help="fail when max absolute acceleration delta exceeds tolerance (m/s²)")
  args = parser.parse_args()
  try:
    if args.command == "capture":
      report = run_capture(args)
    else:
      if args.tolerance is not None and (args.tolerance < 0 or not math.isfinite(args.tolerance)):
        raise ValueError("tolerance must be nonnegative and finite")
      report = compare_reports(json.loads(args.left.read_text()), json.loads(args.right.read_text()), args.vary_model)
    result = json.dumps(report, indent=2, allow_nan=False)
    if args.command == "capture":
      with args.output.open("x", encoding="utf-8") as file:
        file.write(result + "\n")
    else:
      print(result)
  except (KeyError, OSError, subprocess.CalledProcessError, TypeError, ValueError) as exc:
    parser.exit(2, f"planner benchmark unavailable: {exc}\n")
  if (args.command == "compare" and args.tolerance is not None
      and (report["max_abs_accel_delta_mps2"] > args.tolerance or report["different_source_count"] or report["different_stop_count"])):
    return 1
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
