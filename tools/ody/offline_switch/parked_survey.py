"""Summarize parked-signal coverage in existing local rlogs without contacting a device."""

import argparse
import hashlib
import json
import math
import time
import warnings
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass
from pathlib import Path


KENNESAW = "a8522a1463ddb8236a3ca867e056b7043fd79e31"
DEVICE = "deviceState"
PANDA = "pandaStates"
SERVICES = (DEVICE, "carState", "selfdriveState", "selfdriveStateSP", "carControl", PANDA, "managerState")


@dataclass(frozen=True)
class Sample:
  service: str
  time_ns: int
  state: str | None


def _state(event, service: str) -> str | None:
  if not event.valid:
    return None
  data = getattr(event, service)
  match service:
    case "deviceState":
      return "started" if data.started else "offroad"
    case "carState":
      if not data.canValid or data.canTimeout or data.gearShifter == "unknown" or not all(math.isfinite(v) for v in (data.vEgo, data.vEgoRaw)):
        return None
      if data.gearShifter != "park":
        return "outside_park"
      if not data.standstill:
        return "park_not_still"
      return "park_still_brake_set" if data.parkingBrake else "park_still_brake_unset"
    case "selfdriveState":
      return "enabled_or_active" if data.enabled or data.active else "disabled"
    case "selfdriveStateSP":
      if not data._has("mads"):
        return None
      return "mads_enabled_or_active" if data.mads.enabled or data.mads.active else "mads_disabled"
    case "carControl":
      return "actuation_active" if data.latActive or data.longActive else "actuation_inactive"
    case "pandaStates":
      if not len(data) or any(panda.pandaType == "unknown" or panda.heartbeatLost for panda in data):
        return None
      line = "ignition_line_on" if any(panda.ignitionLine for panda in data) else "ignition_line_off"
      can = "ignition_can_on" if any(panda.ignitionCan for panda in data) else "ignition_can_off"
      controls = "controls_allowed" if any(panda.controlsAllowed or panda.controlsAllowedLateral or panda.controlsAllowedLongitudinal
                                          for panda in data) else "controls_disallowed"
      return f"{line}_{can}_{controls}"
    case "managerState":
      processes = {process.name: process.running for process in data.processes if process.name in ("card", "selfdrived")}
      if len(processes) != 2:
        return None
      return ("card_running" if processes["card"] else "card_stopped") + ("_selfdrived_running" if processes["selfdrived"] else "_selfdrived_stopped")
  raise ValueError(f"unexpected survey service: {service}")


def _ms(time_ns: int) -> float:
  return round(time_ns / 1_000_000, 3)


def _summarize_service(service: str, samples: list[Sample], *, receipt_time: bool) -> dict:
  valid = [sample for sample in samples if sample.state is not None]
  gaps = [trial.time_ns - previous.time_ns for previous, trial in zip(valid, valid[1:], strict=False)]
  return {
    "clock": "receipt_monotonic" if receipt_time else "boottime" if service == PANDA else "monotonic",
    "samples": len(samples),
    "invalid_or_unknown": len(samples) - len(valid),
    "states": dict(Counter(sample.state for sample in valid)),
    "max_gap_between_valid_ms": _ms(max(max(gaps), 0)) if gaps else None,
    "valid_timestamp_regressions": sum(gap < 0 for gap in gaps),
  }


def _around_edge(service: str, edge_position: int, stop_position: int, edge_time_ns: int, positions: list[int], samples: list[Sample],
                 *, receipt_time: bool) -> dict:
  index = bisect_right(positions, edge_position)
  before = samples[index - 1] if index else None
  after_window = samples[index:bisect_left(positions, stop_position)]
  after = after_window[0] if after_window else None
  valid_after = [sample for sample in after_window if sample.state is not None]
  states = {"before_state": before.state if before else None, "after_state": after.state if after else None,
            "valid_after_samples": len(valid_after), "unknown_after_samples": len(after_window) - len(valid_after)}
  if service == PANDA and not receipt_time:
    # Panda's C++ publisher uses CLOCK_BOOTTIME. The Python edge timestamp
    # uses CLOCK_MONOTONIC. Suspend can shift the difference between them.
    return {**states, "basis": "recorded_order_only"}
  return {**states, "basis": "receipt_monotonic" if receipt_time else "recorded_order_and_monotonic",
          "before_age_ms": _ms(edge_time_ns - before.time_ns) if before else None,
          "after_delay_ms": _ms(after.time_ns - edge_time_ns) if after else None,
          "last_valid_after_ms": _ms(valid_after[-1].time_ns - edge_time_ns) if valid_after else None}


def summarize(samples: list[Sample], *, receipt_time: bool = False) -> dict:
  by_service: dict[str, list[Sample]] = {name: [] for name in SERVICES}
  positions: dict[str, list[int]] = {name: [] for name in SERVICES}
  for position, sample in enumerate(samples):
    by_service[sample.service].append(sample)
    positions[sample.service].append(position)

  edges = []
  device = by_service[DEVICE]
  for index in range(1, len(device)):
    previous, current = device[index - 1], device[index]
    if (previous.state, current.state) != ("started", "offroad") or current.time_ns <= previous.time_ns:
      continue
    position = positions[DEVICE][index]
    stop = next((i for i in range(index + 1, len(device)) if device[i].state != "offroad"), None)
    stop_position = positions[DEVICE][stop] if stop is not None else len(samples)
    edges.append({"preceding_started_age_ms": _ms(current.time_ns - previous.time_ns),
                  "window_ended_by": (device[stop].state or "unknown_device_state") if stop is not None else "end_of_input",
                  "streams": {service: _around_edge(service, position, stop_position, current.time_ns, positions[service], by_service[service],
                                                    receipt_time=receipt_time)
                              for service in SERVICES}})
  return {"services": {service: _summarize_service(service, by_service[service], receipt_time=receipt_time) for service in SERVICES},
          "reported_offroad_edges": edges}


def survey_file(path: Path) -> dict:
  from openpilot.tools.lib.logreader import LogReader

  if path.name not in ("rlog", "rlog.zst", "rlog.bz2") or not path.is_file():
    raise ValueError("expected a local full rlog file")
  payload = path.read_bytes()
  if not payload:
    raise ValueError("empty rlog file")
  samples = []
  source_matches = set()
  car_matches = set()
  closing_sentinel = None
  with warnings.catch_warnings():
    # LogReader can otherwise return a successfully parsed prefix of a corrupt log.
    warnings.filterwarnings("error", message="Corrupted events detected", category=RuntimeWarning)
    for event in LogReader.from_bytes(payload):
      service = event.which()
      if service in SERVICES:
        samples.append(Sample(service, event.logMonoTime, _state(event, service)))
      elif service == "initData" and event.valid:
        source_matches.add(event.initData.gitCommit == KENNESAW and not event.initData.dirty)
      elif service == "carParams" and event.valid and event.carParams.carFingerprint:
        car_matches.add(event.carParams.carFingerprint == "HONDA_ODYSSEY_5G_MMR")
      elif service == "sentinel" and event.sentinel.type in ("endOfSegment", "endOfRoute"):
        closing_sentinel = str(event.sentinel.type)
  return {
    "source_sha256": hashlib.sha256(payload).hexdigest(),
    "reported_clean_kennesaw": None if not source_matches else source_matches == {True},
    "reported_odyssey_5g": None if not car_matches else car_matches == {True},
    "closing_sentinel": closing_sentinel,
    **summarize(samples),
  }


def observe_existing_topics(seconds: int) -> dict:
  from openpilot.cereal import messaging

  if seconds <= 0:
    raise ValueError("observation duration must be positive")
  poller = messaging.Poller()
  for service in SERVICES:
    messaging.sub_sock(service, poller, conflate=True)
  samples = []
  start = time.monotonic_ns()
  end = start + seconds * 1_000_000_000
  now = start
  while now < end:
    for sock in poller.poll(min(100, max(1, (end - now) // 1_000_000))):
      event = messaging.recv_one_or_none(sock)
      now = time.monotonic_ns()
      if event is not None and now < end:
        service = event.which()
        if service in SERVICES:
          samples.append(Sample(service, now, _state(event, service)))
    now = time.monotonic_ns()
  report = summarize(samples, receipt_time=True)
  last_valid = {sample.service: sample.time_ns for sample in samples if sample.state is not None}
  for name, service in report["services"].items():
    service["last_valid_age_at_end_ms"] = _ms(now - last_valid[name]) if name in last_valid else None
  return {"scope": "read-only local receipt coverage", "observed_ms": _ms(now - start), **report}


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("rlog", type=Path, nargs="*", help="local full rlogs, reported independently in input order")
  parser.add_argument("--observe-seconds", type=int, help="subscribe to existing local topics for a bounded read-only survey")
  args = parser.parse_args()
  if bool(args.rlog) == (args.observe_seconds is not None):
    parser.error("supply local rlogs or an explicit observation duration")
  if args.observe_seconds is not None:
    if args.observe_seconds <= 0:
      parser.error("observation duration must be positive")
    print(json.dumps(observe_existing_topics(args.observe_seconds), indent=2, sort_keys=True))
    return
  reports = []
  for index, path in enumerate(args.rlog, start=1):
    try:
      reports.append(survey_file(path))
    except Exception as exc:
      # Reader exceptions can contain private route names or paths.
      parser.exit(1, f"Could not audit rlog input {index} ({type(exc).__name__})\n")
  print(json.dumps({"scope": "historical telemetry coverage only", "reports": reports}, indent=2, sort_keys=True))


if __name__ == "__main__":
  main()
