import hashlib
import threading
import time

import pytest

from tools.ody.offline_switch import parked_survey as survey


def sample(service, time_ms, state):
  return survey.Sample(service, time_ms * 1_000_000, state)


def test_edge_preserves_observed_stale_and_silent_streams():
  report = survey.summarize([
    sample("managerState", 0, "card_running_selfdrived_running"),
    sample("deviceState", 4_200, "started"),
    sample("carState", 4_990, "park_still_brake_set"),
    sample("deviceState", 5_000, "offroad"),
    sample("carState", 5_060, "park_still_brake_unset"),
    sample("carState", 5_180, "park_still_brake_unset"),
  ])

  (edge,) = report["reported_offroad_edges"]
  assert edge["preceding_started_age_ms"] == 800
  assert edge["window_ended_by"] == "end_of_input"
  streams = edge["streams"]
  assert streams["carState"] == {
    "before_state": "park_still_brake_set", "after_state": "park_still_brake_unset",
    "before_age_ms": 10, "after_delay_ms": 60, "basis": "recorded_order_and_monotonic",
    "last_valid_after_ms": 180, "valid_after_samples": 2, "unknown_after_samples": 0,
  }
  assert streams["managerState"]["before_age_ms"] == 5_000
  assert streams["managerState"]["after_state"] is None
  assert streams["managerState"]["after_delay_ms"] is None
  assert streams["selfdriveState"] == {
    "before_state": None, "after_state": None, "before_age_ms": None, "after_delay_ms": None,
    "basis": "recorded_order_and_monotonic", "last_valid_after_ms": None, "valid_after_samples": 0, "unknown_after_samples": 0,
  }
  assert report["services"]["selfdriveState"]["samples"] == 0
  assert report["services"]["selfdriveState"]["states"] == {}
  assert report["services"]["selfdriveState"]["max_gap_between_valid_ms"] is None
  assert report["services"]["carState"]["max_gap_between_valid_ms"] == 120


def test_invalid_device_observation_prevents_edge_across_unknown():
  report = survey.summarize([
    sample("deviceState", 100, "started"),
    sample("deviceState", 110, None),
    sample("deviceState", 120, "offroad"),
    sample("deviceState", 130, "offroad"),
    sample("deviceState", 200, "started"),
    sample("deviceState", 215, "offroad"),
  ])

  (edge,) = report["reported_offroad_edges"]
  assert edge["preceding_started_age_ms"] == 15
  assert report["services"]["deviceState"]["invalid_or_unknown"] == 1
  assert report["services"]["deviceState"]["states"] == {"started": 2, "offroad": 3}


@pytest.mark.parametrize("second_time", [100, 90], ids=["same-timestamp", "regressed-timestamp"])
def test_nonincreasing_device_timestamps_do_not_create_edges(second_time):
  report = survey.summarize([sample("deviceState", 100, "started"), sample("deviceState", second_time, "offroad")])

  assert report["reported_offroad_edges"] == []
  assert report["services"]["deviceState"]["valid_timestamp_regressions"] == (second_time < 100)


def test_recorded_order_is_preserved_and_panda_clock_is_never_compared_to_device():
  report = survey.summarize([
    sample("deviceState", 500, "started"),
    sample("pandaStates", 50_000, "ignition_on"),
    sample("carControl", 1_020, "actuation_active"),
    sample("deviceState", 1_000, "offroad"),
    sample("carControl", 990, "actuation_inactive"),
    sample("pandaStates", 50_100, "ignition_off"),
  ])

  (edge,) = report["reported_offroad_edges"]
  assert edge["streams"]["pandaStates"] == {
    "before_state": "ignition_on", "after_state": "ignition_off", "basis": "recorded_order_only",
    "valid_after_samples": 1, "unknown_after_samples": 0,
  }
  assert report["services"]["pandaStates"]["clock"] == "boottime"
  assert report["services"]["pandaStates"]["max_gap_between_valid_ms"] == 100
  assert edge["streams"]["carControl"] == {
    "before_state": "actuation_active", "after_state": "actuation_inactive", "before_age_ms": -20, "after_delay_ms": -10,
    "basis": "recorded_order_and_monotonic", "last_valid_after_ms": -10, "valid_after_samples": 1, "unknown_after_samples": 0,
  }
  assert report["services"]["carControl"]["valid_timestamp_regressions"] == 1


def test_common_local_receipt_clock_can_time_panda_observations():
  report = survey.summarize([
    sample("deviceState", 500, "started"),
    sample("pandaStates", 990, "ignition_on"),
    sample("deviceState", 1_000, "offroad"),
    sample("pandaStates", 1_100, "ignition_off"),
  ], receipt_time=True)

  (edge,) = report["reported_offroad_edges"]
  assert edge["streams"]["pandaStates"] == {
    "before_state": "ignition_on", "after_state": "ignition_off", "before_age_ms": 10, "after_delay_ms": 100,
    "basis": "receipt_monotonic", "last_valid_after_ms": 100, "valid_after_samples": 1, "unknown_after_samples": 0,
  }
  assert report["services"]["pandaStates"]["clock"] == "receipt_monotonic"


def test_nearby_invalid_car_sample_is_not_replaced_by_older_valid_park():
  report = survey.summarize([
    sample("deviceState", 50, "started"),
    sample("carState", 70, "park_still_brake_set"),
    sample("carState", 90, None),
    sample("deviceState", 100, "offroad"),
  ])

  (edge,) = report["reported_offroad_edges"]
  assert edge["streams"]["carState"]["before_state"] is None
  assert edge["streams"]["carState"]["after_state"] is None
  assert report["services"]["carState"]["invalid_or_unknown"] == 1
  assert report["services"]["carState"]["states"] == {"park_still_brake_set": 1}


@pytest.mark.parametrize("device_state,reason", [("started", "started"), (None, "unknown_device_state")])
def test_edge_window_excludes_samples_after_restart_or_unknown_device_state(device_state, reason):
  report = survey.summarize([
    sample("deviceState", 100, "started"),
    sample("deviceState", 200, "offroad"),
    sample("carState", 210, None),
    sample("pandaStates", 60_000, "ignition_off"),
    sample("carState", 220, "park_still_brake_set"),
    sample("deviceState", 230, "offroad"),
    sample("deviceState", 240, device_state),
    sample("carState", 250, "outside_park"),
    sample("pandaStates", 60_010, "ignition_on"),
    sample("managerState", 260, "card_running_selfdrived_running"),
  ])

  (edge,) = report["reported_offroad_edges"]
  assert edge["window_ended_by"] == reason
  assert edge["streams"]["carState"] == {
    "before_state": None, "after_state": None, "before_age_ms": None, "after_delay_ms": 10,
    "basis": "recorded_order_and_monotonic", "last_valid_after_ms": 20, "valid_after_samples": 1, "unknown_after_samples": 1,
  }
  assert edge["streams"]["pandaStates"] == {
    "before_state": None, "after_state": "ignition_off", "basis": "recorded_order_only",
    "valid_after_samples": 1, "unknown_after_samples": 0,
  }
  assert edge["streams"]["managerState"]["after_state"] is None
  assert report["services"]["managerState"]["samples"] == 1


@pytest.fixture
def native_events():
  from openpilot.cereal import log

  def event(service, **fields):
    msg = log.Event.new_message(valid=True, logMonoTime=fields.pop("time_ms", 0) * 1_000_000)
    data = msg.init(service)
    for field, value in fields.items():
      setattr(data, field, value)
    return msg.to_bytes()

  return event


def test_real_compressed_rlog_reports_provenance_edge_and_unknown_car_sample(tmp_path, native_events):
  import zstandard

  raw = b"".join((
    native_events("initData", gitCommit=survey.KENNESAW, dirty=False),
    native_events("carParams", carFingerprint="HONDA_ODYSSEY_5G_MMR"),
    native_events("deviceState", time_ms=1_000, started=True),
    native_events("carState", time_ms=1_015, gearShifter="park", canValid=True, standstill=True, parkingBrake=True),
    native_events("deviceState", time_ms=1_020, started=False),
    native_events("carState", time_ms=1_025, gearShifter="park", canValid=True, canTimeout=True, standstill=True),
    native_events("sentinel", time_ms=1_030, type="endOfRoute"),
  ))
  payload = zstandard.compress(raw)
  path = tmp_path / "rlog.zst"
  path.write_bytes(payload)

  report = survey.survey_file(path)

  assert report["source_sha256"] == hashlib.sha256(payload).hexdigest()
  assert report["reported_clean_kennesaw"] is True
  assert report["reported_odyssey_5g"] is True
  assert report["closing_sentinel"] == "endOfRoute"
  (edge,) = report["reported_offroad_edges"]
  assert edge["streams"]["carState"]["before_state"] == "park_still_brake_set"
  assert edge["streams"]["carState"]["after_state"] is None
  assert edge["streams"]["carState"]["after_delay_ms"] == 5
  assert edge["streams"]["carState"]["last_valid_after_ms"] is None
  assert edge["streams"]["carState"]["unknown_after_samples"] == 1
  assert report["services"]["carState"]["invalid_or_unknown"] == 1


def test_corrupt_tail_does_not_return_a_valid_prefix_report(tmp_path, native_events):
  path = tmp_path / "rlog"
  prefix = native_events("deviceState", time_ms=100, started=True)
  prefix += native_events("deviceState", time_ms=110, started=False)
  path.write_bytes(prefix + b"\xff" * 8)

  with pytest.raises(RuntimeWarning, match="Corrupted events detected"):
    survey.survey_file(path)


def test_passive_ipc_observes_signal_lapse_after_offroad_edge():
  from openpilot.cereal import messaging
  from openpilot.common.prefix import OpenpilotPrefix

  with OpenpilotPrefix():
    publisher = messaging.PubMaster(["deviceState", "carState", "pandaStates"])

    def publish():
      for tick in range(48):
        device = messaging.new_message("deviceState", valid=True)
        device.deviceState.started = tick < 16
        publisher.send("deviceState", device)
        if tick < 19:
          car = messaging.new_message("carState", valid=True)
          car.carState.canValid = True
          car.carState.gearShifter = "park"
          car.carState.standstill = True
          car.carState.parkingBrake = True
          publisher.send("carState", car)
        panda = messaging.new_message("pandaStates", size=1, valid=True)
        panda.pandaStates[0].pandaType = "redPanda"
        panda.logMonoTime += 30_000_000_000
        publisher.send("pandaStates", panda)
        time.sleep(0.025)

    producer = threading.Thread(target=publish)
    producer.start()
    try:
      report = survey.observe_existing_topics(2)
    finally:
      producer.join()

  (edge,) = report["reported_offroad_edges"]
  assert edge["streams"]["carState"]["after_state"] == "park_still_brake_set"
  assert edge["streams"]["pandaStates"]["basis"] == "receipt_monotonic"
  services = report["services"]
  assert services["carState"]["last_valid_age_at_end_ms"] > services["pandaStates"]["last_valid_age_at_end_ms"]
  assert services["selfdriveState"]["last_valid_age_at_end_ms"] is None
