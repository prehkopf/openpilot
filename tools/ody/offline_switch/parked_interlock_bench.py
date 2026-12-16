"""Exercise freshness and parked-evidence refusals with local fixture IPC and a real directory handoff."""

import argparse
import json
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from app_exchange import DirectoryHandoff, HandoffStatus
from bench import BenchError
from parked_survey import PANDA, _state
from run_source_bench import BASELINE, REVISIONS, _source_bundle
from source_inventory import InventoryError
from updater_bench import _require, _require_bench


# Fixture limits. The live survey must establish actual producer coverage and clocks.
REQUIRED = {
  "deviceState": ("offroad", 1_250_000_000),
  "carState": ("park_still_brake_set", 250_000_000),
  PANDA: ("ignition_line_off_ignition_can_off_controls_disallowed", 400_000_000),
  "selfdriveState": ("disabled", 250_000_000),
  "selfdriveStateSP": ("mads_disabled", 250_000_000),
  "carControl": ("actuation_inactive", 250_000_000),
  "managerState": ("card_stopped_selfdrived_stopped", 1_250_000_000),
}
MAX_PARKED_SPEED = 0.05


def _source_now(service: str) -> int:
  return time.clock_gettime_ns(time.CLOCK_BOOTTIME) if service == PANDA else time.monotonic_ns()


@dataclass(frozen=True)
class LatestSample:
  source: int
  receipt: int
  refusal: str | None


class ParkedFixtureGate:
  def __init__(self):
    from openpilot.cereal import messaging

    self.sockets = {name: messaging.sub_sock(name, conflate=False) for name in REQUIRED}
    self.latest: dict[str, LatestSample] = {}
    self.high_water: dict[str, int] = {}
    self.latched: dict[str, str] | None = None

  @contextmanager
  def watch(self):
    _require(self.latched is None, "a parked observation window is already active")
    self.latched = {}
    try:
      yield
    finally:
      self.latched = None

  def _retain_fault(self, service: str, reason: str | None) -> None:
    if self.latched is not None and reason is not None:
      self.latched.setdefault(service, reason)

  def _ingest(self, service, event) -> None:
    receipt = time.monotonic_ns()
    required, limit = REQUIRED[service]
    if event.which() != service:
      self.latest[service] = LatestSample(0, receipt, "unexpected_service")
      self._retain_fault(service, "unexpected_service")
      return
    source = event.logMonoTime
    source_age = _source_now(service) - source
    if source_age < 0:
      refusal = "future_source"
    elif source == 0 or source_age > limit:
      refusal = "expired_source"
    elif source <= self.high_water.get(service, 0):
      refusal = "nonincreasing_source"
    else:
      previous = self.high_water.get(service)
      if previous is not None and source - previous > limit:
        self._retain_fault(service, "source_gap")
      self.high_water[service] = source
      state = _state(event, service)
      if state is None:
        refusal = "invalid_or_unknown"
      elif state != required:
        refusal = state
      elif service == "carState" and max(abs(event.carState.vEgo), abs(event.carState.vEgoRaw)) > MAX_PARKED_SPEED:
        refusal = "parked_speed_conflict"
      else:
        refusal = None
    self.latest[service] = LatestSample(source, receipt, refusal)
    self._retain_fault(service, refusal)

  def observe(self) -> dict[str, str]:
    from openpilot.cereal import messaging

    backlog = {}
    for service, socket in self.sockets.items():
      for _ in range(64):
        event = messaging.recv_one_or_none(socket)
        if event is None:
          break
        self._ingest(service, event)
      else:
        backlog[service] = "unread_backlog"
    now = time.monotonic_ns()
    reasons = {}
    for service, (_, limit) in REQUIRED.items():
      sample = self.latest.get(service)
      if sample is None:
        reasons[service] = "missing"
      elif now - sample.receipt > limit:
        reasons[service] = "expired_receipt"
      elif sample.refusal is not None:
        reasons[service] = sample.refusal
      elif not 0 <= _source_now(service) - sample.source <= limit:
        reasons[service] = "expired_source"
    reasons.update(backlog)
    for service, reason in reasons.items():
      self._retain_fault(service, reason)
    return reasons

  def problems(self) -> dict[str, str]:
    return {**self.observe(), **(self.latched or {})}

  def status(self, *, runtime_stopped: bool) -> HandoffStatus:
    return HandoffStatus(parked=not self.problems(), runtime_stopped=runtime_stopped, observed_at=time.monotonic())


@contextmanager
def _publisher():
  from openpilot.cereal import messaging

  control = {"fault": "", "replay_time": 0}
  stop = threading.Event()

  def publish():
    publisher = messaging.PubMaster(REQUIRED)
    while not stop.is_set():
      fault = control["fault"]
      for name in REQUIRED:
        if name == "carState" and fault == "silent_car":
          continue
        size = {PANDA: 1}.get(name)
        event = messaging.new_message(name, size=size, valid=not (name == "carState" and fault == "invalid_car"))
        event.logMonoTime = _source_now(name)
        if name == "deviceState":
          event.deviceState.started = fault == "device_started"
        elif name == "carState":
          car = event.carState
          car.canValid = True
          car.gearShifter = "park"
          car.parkingBrake = fault != "released_brake"
          car.standstill = True
          car.vEgoRaw = 1.0 if fault == "moving_car" else 0.0
          if fault == "old_source":
            event.logMonoTime -= 1_000_000_000
          if fault == "future_source":
            event.logMonoTime += 1_000_000_000
          if fault == "replay_source":
            event.logMonoTime = control["replay_time"]
        elif name == PANDA:
          event.pandaStates[0].pandaType = "redPanda"
          event.pandaStates[0].controlsAllowed = fault == "panda_allows_control"
        elif name == "selfdriveStateSP":
          event.selfdriveStateSP.mads.enabled = fault == "active_mads"
        elif name == "carControl":
          event.carControl.latActive = fault == "active_actuation"
        elif name == "managerState":
          processes = event.managerState.init("processes", 2)
          for process, label in zip(processes, ("card", "selfdrived"), strict=True):
            process.name = label
        publisher.send(name, event)
      stop.wait(0.02)

  producer = threading.Thread(target=publish)
  producer.start()
  try:
    yield control
  finally:
    stop.set()
    producer.join(timeout=5)
    _require(not producer.is_alive(), "fixture publisher did not stop")


def _wait_for(gate: ParkedFixtureGate, expected: dict, *, current_only: bool = False) -> None:
  deadline = time.monotonic() + 5
  while time.monotonic() <= deadline:
    observed = gate.observe() if current_only else gate.problems()
    if observed == expected:
      return
    time.sleep(0.01)
  raise BenchError(f"parked fixture did not observe {expected}, last result was {observed}")


def _refuse(handoff: DirectoryHandoff, action) -> None:
  journal = handoff.selector.state.read_bytes()
  active_inode = handoff.active.stat().st_ino
  try:
    action()
  except BenchError as exc:
    if str(exc) != "fresh positive parked evidence is required":
      raise
  else:
    raise BenchError("the handoff admitted inadequate parked evidence")
  _require(handoff.selector.state.read_bytes() == journal and handoff.active.stat().st_ino == active_inode,
           "the parked refusal changed the app or journal")


def run(checkouts: Path) -> dict:
  from openpilot.cereal import messaging
  from openpilot.common.prefix import OpenpilotPrefix

  _require(Path(messaging.__file__).resolve().is_relative_to(checkouts / BASELINE), "use the verified Kennesaw native messaging stack")
  with TemporaryDirectory(prefix="rp75-parked-evidence-") as scratch, OpenpilotPrefix():
    root = Path(scratch)
    bundles = {build: _source_bundle(checkouts / build, root / build, revision)[0] for build, revision in REVISIONS.items()}
    gate = ParkedFixtureGate()
    status = partial(gate.status, runtime_stopped=True)
    handoff = DirectoryHandoff.create(root, BASELINE, bundles, status)
    _wait_for(gate, dict.fromkeys(REQUIRED, "missing"))
    _refuse(handoff, handoff.begin_boot)
    faults = {
      "silent_car": {"carState": "expired_receipt"}, "old_source": {"carState": "expired_source"},
      "future_source": {"carState": "future_source"}, "replay_source": {"carState": "nonincreasing_source"},
      "invalid_car": {"carState": "invalid_or_unknown"}, "moving_car": {"carState": "parked_speed_conflict"},
      "released_brake": {"carState": "park_still_brake_unset"}, "device_started": {"deviceState": "started"},
      "panda_allows_control": {PANDA: "ignition_line_off_ignition_can_off_controls_allowed"},
      "active_mads": {"selfdriveStateSP": "mads_enabled_or_active"}, "active_actuation": {"carControl": "actuation_active"},
    }
    with _publisher() as control:
      _wait_for(gate, {})
      handoff.check_boot(lambda attempt, lease: None, build=BASELINE)
      for fault, expected in faults.items():
        control["replay_time"] = gate.high_water["carState"]
        control["fault"] = fault
        _wait_for(gate, expected)
        _refuse(handoff, partial(handoff.choose, "ody-test"))
        _refuse(handoff, handoff.begin_boot)
        control["fault"] = ""
        _wait_for(gate, {})

      recovery = {}
      for candidate in ("ody-test", "ody-next"):
        handoff.choose(candidate)
        trial = handoff.begin_boot()
        reserve = handoff.rollback.stat().st_ino
        _require(trial.build == candidate, "the pending parked-evidence fixture selected the wrong build")
        control["fault"] = "silent_car"
        _wait_for(gate, faults["silent_car"])
        _refuse(handoff, partial(handoff.confirm_boot, trial))
        handoff = DirectoryHandoff(handoff.root, BASELINE, bundles, status)
        _refuse(handoff, handoff.begin_boot)
        control["fault"] = ""
        _wait_for(gate, {})
        restored, _ = handoff.check_boot(lambda attempt, lease: None)
        _require(restored.build == BASELINE and handoff.active.stat().st_ino == reserve, "fresh Park did not restore protected Kennesaw")
        recovery[candidate] = {"stale_park_refused_confirmation_and_recovery": True, "fresh_park_restored_reserved_kennesaw": True}

      def status_after_staging():
        if any(handoff.root.glob("exchange-*")):
          control["fault"] = "silent_car"
          _wait_for(gate, faults["silent_car"], current_only=True)
          control["fault"] = ""
          _wait_for(gate, {}, current_only=True)
        return status()

      original = handoff.active.stat().st_ino
      handoff = DirectoryHandoff(handoff.root, BASELINE, bundles, status_after_staging)
      with gate.watch():
        handoff.choose("ody-test")
        try:
          handoff.begin_boot()
        except BenchError as exc:
          if str(exc) != "fresh positive parked evidence is required":
            raise
          _require(gate.latched is not None and gate.latched.keys() == {"carState"}
                   and gate.latched["carState"] in ("expired_source", "expired_receipt") and handoff.active.stat().st_ino == original,
                   "the staged evidence lapse did not preserve the active Kennesaw app")
          pending = handoff.selector._read()
          _require(pending.build == "ody-test" and pending.attempt is not None, "the interrupted staging did not preserve the pending trial")
        else:
          raise BenchError("the handoff forgot a parked-evidence lapse when fresh packets resumed")
      handoff = DirectoryHandoff(handoff.root, BASELINE, bundles, status)
      restored, _ = handoff.check_boot(lambda attempt, lease: None)
      _require(restored.build == BASELINE and handoff.active.stat().st_ino == original,
               "recovery from the unexchanged trial did not keep the original Kennesaw app")

    return {"scope": "private Kennesaw messaging IPC with synthetic service publishers and off-device directory exchange",
            "revisions": REVISIONS, "missing_initial_evidence_refused": True,
            "fixture_stream_age_limits_ms": {name: limit // 1_000_000 for name, (_, limit) in REQUIRED.items()},
            "fixture_car_speed_limit_mps": MAX_PARKED_SPEED,
            "source_clocks": {name: "boottime" if name == PANDA else "monotonic" for name in REQUIRED},
            "faults_refused_for_selection_and_boot": faults, "pending_trial_recovery": recovery,
            "staging_lapse_latched_after_fresh_packets_resumed": True}


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("checkouts", type=Path, help="parent of the exact worktrees with native Kennesaw messaging and signed bench Panda builds")
  args = parser.parse_args()
  try:
    _require_bench()
    print(json.dumps(run(args.checkouts.resolve()), indent=2, sort_keys=True))
  except (BenchError, InventoryError, OSError) as exc:
    parser.exit(1, f"Parked evidence bench failed: {exc}\n")


if __name__ == "__main__":
  main()
