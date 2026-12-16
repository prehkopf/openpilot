"""Compose the portable PC handoff's synthetic platform and parked observers."""

import hashlib
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from app_exchange import HandoffStatus
from bench import PANDA_APP, PANDA_BOOTSTUB, BenchError, BootAttempt, Bundle
from bench_lifecycle import StoreIdentity
from manager_prepare_bench import _run_case
from panda_firmware import InstalledPlatform, _signed_parts, verify_installed_platform
from parked_interlock_bench import ParkedFixtureGate, _publisher
from run_source_bench import BASELINE
from updater_bench import _require


class ParkMonitor:
  def __init__(self):
    self.lock = threading.Lock()
    self.failure = None
    self.problems = {"monitor": "unavailable"}
    self.observed_at = 0.0
    self.latched = False
    self.watching = False

  def poll(self, stop: threading.Event) -> None:
    try:
      gate = ParkedFixtureGate()
      while not stop.is_set():
        issues = gate.problems()
        now = time.monotonic()
        with self.lock:
          if self.watching and (issues or now - self.observed_at > 0.25):
            self.latched = True
          self.problems, self.observed_at = issues, now
        stop.wait(0.02)
    except Exception as exc:
      with self.lock:
        self.failure = exc

  def status(self) -> HandoffStatus:
    with self.lock:
      if self.failure is not None:
        raise BenchError("parked fixture monitor stopped unexpectedly") from self.failure
      fresh = not self.problems and not self.latched and 0 <= time.monotonic() - self.observed_at <= 0.25
      return HandoffStatus(parked=fresh, runtime_stopped=True, observed_at=self.observed_at)

  def await_issues(self, expected: dict) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
      with self.lock:
        if self.failure is not None:
          raise BenchError("parked fixture monitor stopped unexpectedly") from self.failure
        if self.problems == expected and 0 <= time.monotonic() - self.observed_at <= 0.25:
          return
      time.sleep(0.02)
    raise BenchError(f"parked fixture did not produce the expected diagnostic: {expected}")

  @contextmanager
  def watch(self):
    with self.lock:
      _require(not self.watching, "another fixture handoff already owns the parked observation window")
      self.watching = True
      self.latched = False
    try:
      yield
    finally:
      with self.lock:
        self.watching = False
        self.latched = False


class GuardedRuntimeFixture:
  def __init__(self, monitor: ParkMonitor, control: dict, baseline: Bundle):
    self.monitor = monitor
    self.control = control
    self.signature = _signed_parts((baseline.root / PANDA_APP).read_bytes())[1]
    self.signature_digest = hashlib.sha256(self.signature).hexdigest()
    self.bootstub_digest = baseline.files[PANDA_BOOTSTUB]
    self.platform_failure = False

  def platform_guard(self) -> None:
    signature = self.signature if not self.platform_failure else self.signature[:-1] + bytes((self.signature[-1] ^ 1,))
    scope = "rp75-portable-bench-boot"
    witness = InstalledPlatform(time.monotonic(), scope, "19.9", True, "application", signature, self.bootstub_digest)
    verify_installed_platform(witness, now=time.monotonic(), boot_scope=scope, expected_signature_sha256=self.signature_digest,
                              expected_bootstub_sha256=self.bootstub_digest)

  def apply_fault(self, build: str) -> str:
    if build == "ody-test":
      self.control["fault"] = "silent_car"
      self.monitor.await_issues({"carState": "expired_receipt"})
      return "fresh positive parked evidence is required"
    self.platform_failure = True
    return "the installed Panda application signature differs"

  def restore_evidence(self) -> None:
    self.platform_failure = False
    self.control["fault"] = ""
    self.monitor.await_issues({})

  @staticmethod
  def prepare_manager(active: Path, attempt: BootAttempt, lease: int, settings_identity: StoreIdentity) -> dict:
    receipt = _run_case(active, attempt.build, "persisted-only", lease, settings_identity=settings_identity)
    _require(receipt["ready_for_offline_identity"], "the selected manager did not establish its local fixture identity")
    return receipt


@contextmanager
def guarded_runtime(checkouts: Path, baseline: Bundle):
  from openpilot.cereal import messaging
  from openpilot.common.prefix import OpenpilotPrefix

  _require(Path(messaging.__file__).resolve().is_relative_to(checkouts / BASELINE), "use the verified Kennesaw native messaging stack")
  with OpenpilotPrefix(), _publisher() as control:
    monitor = ParkMonitor()
    stop = threading.Event()
    consumer = threading.Thread(target=monitor.poll, args=(stop,))
    consumer.start()
    try:
      monitor.await_issues({})
      yield GuardedRuntimeFixture(monitor, control, baseline)
    finally:
      stop.set()
      consumer.join(timeout=5)
      _require(not consumer.is_alive(), "guarded fixture consumer did not stop")
