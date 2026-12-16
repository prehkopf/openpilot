"""Exercise the stock Panda startup decisions and offline handoff admission without hardware I/O."""

import argparse
import ast
import hashlib
import json
import os
import time
from dataclasses import replace
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from app_exchange import DirectoryHandoff, HandoffStatus
from bench import BenchError, PANDA_APP
from panda_firmware import InstalledPlatform, _signed_parts, verify_installed_platform
from run_source_bench import BASELINE, REVISIONS, _source_bundle
from source_inventory import InventoryError, _git
from updater_bench import _require, _require_bench


PANDAD = "openpilot/selfdrive/pandad/pandad.py"
STOCK_FUNCTIONS = {"flash_panda", "check_panda_support", "main"}
BOOT_SCOPE = "rp75-simulated-current-boot"


class RepeatedStockLoop(BaseException):
  """Stop a changed stock control flow instead of running an unbounded fixture loop."""


def _simulate_stock(source: bytes, expected: bytes, observed: bytes, *, bootstub: bool = False, dfu: bool = False) -> list[str]:
  events = []
  calls = 0
  handlers = {}

  class Panda:
    SUPPORTED_DEVICES = (b"fixture",)

    def __init__(self, serial):
      self.bootstub = bootstub
      self.signature = observed

    def __enter__(self):
      return self

    def __exit__(self, *args):
      self.close()

    @staticmethod
    def list():
      return ["internal-fixture"]

    @staticmethod
    def spi_list():
      return ["internal-fixture"]

    def get_type(self):
      return self.SUPPORTED_DEVICES[0]

    def is_internal(self):
      return True

    def health(self):
      return {"heartbeat_lost": False}

    def get_version(self):
      return "fixture"

    def get_signature(self):
      return self.signature

    def flash(self):
      events.append("application_flash_requested")
      self.signature = expected

    def recover(self, *, reset):
      _require(not reset, "the internal Panda fixture requested the external reset path")
      events.append("bootstub_flash_requested")
      self.bootstub = False

    def close(self):
      pass

  def event(name, **kwargs):
    nonlocal calls
    if name == "pandad.flash_and_connect":
      calls += 1
      if calls != 1:
        raise RepeatedStockLoop("stock startup retried before the simulated service started")

  def service_start(args, *, cwd):
    _require(args == ["./pandad"] and cwd == "/fixture/openpilot/selfdrive/pandad", "unexpected stock Panda service invocation")
    events.append("panda_service_start_requested")
    return SimpleNamespace(wait=lambda: handlers[2](2, None), send_signal=lambda signal: None)

  class FixtureUsbError(Exception):
    pass

  class PandaDFU:
    def __init__(self, serial):
      _require(serial == "dfu-fixture", "unexpected DFU fixture identity")

    @staticmethod
    def list():
      return ["dfu-fixture"] if dfu else []

    def recover(self):
      events.append("dfu_recovery_requested")

  def log(*args, **kwargs):
    pass

  globals_ = {
    "__builtins__": {"list": list, "str": str, "set": set, "len": len, "AssertionError": AssertionError, "Exception": Exception},
    "BASEDIR": "/fixture", "os": SimpleNamespace(environ={}, path=os.path), "Panda": Panda,
    "PandaDFU": PandaDFU, "PandaProtocolMismatch": FixtureUsbError,
    "usb1": SimpleNamespace(USBErrorNoDevice=FixtureUsbError, USBErrorPipe=FixtureUsbError),
    "get_expected_signature": lambda: expected, "flash_rivian_long": lambda serials: None,
    "signal": SimpleNamespace(SIGINT=2, signal=handlers.__setitem__), "time": SimpleNamespace(sleep=lambda seconds: None),
    "subprocess": SimpleNamespace(Popen=service_start),
    "cloudlog": SimpleNamespace(info=log, warning=log, exception=log, event=event),
    "HARDWARE": SimpleNamespace(reset_internal_panda=lambda: events.append("internal_reset_requested"),
                                recover_internal_panda=lambda: events.append("internal_recovery_requested")),
  }

  tree = ast.parse(source, filename=PANDAD)
  functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in STOCK_FUNCTIONS]
  _require({node.name for node in functions} == STOCK_FUNCTIONS, "the pinned wrapper function set changed")
  exec(compile(ast.Module(body=functions, type_ignores=[]), PANDAD, "exec"), globals_)
  try:
    globals_["main"]()
  except RepeatedStockLoop as exc:
    raise BenchError(str(exc)) from exc
  return events


def _stock_results(source: bytes, expected: bytes) -> dict:
  other = expected[:-1] + bytes((expected[-1] ^ 1,))
  report = {
    "matching_application": _simulate_stock(source, expected, expected),
    "same_log_prefix_different_application": _simulate_stock(source, expected, other),
    "application_fails_to_leave_bootstub": _simulate_stock(source, expected, expected, bootstub=True),
    "matching_application_with_dfu_peer": _simulate_stock(source, expected, expected, dfu=True),
  }
  reset, flash, start = "internal_reset_requested", "application_flash_requested", "panda_service_start_requested"
  _require(report == {
    "matching_application": [reset, start],
    "same_log_prefix_different_application": [reset, flash, start],
    "application_fails_to_leave_bootstub": [reset, flash, "internal_recovery_requested", "bootstub_flash_requested", start],
    "matching_application_with_dfu_peer": [reset, "dfu_recovery_requested", start],
  }, "stock Panda startup did not follow the expected isolated decision paths")
  return report


def _refusal(controller: DirectoryHandoff, action, expected: str) -> str:
  journal = controller.selector.state.read_bytes()
  active = controller.active.stat().st_ino
  try:
    action()
  except BenchError as exc:
    if expected != str(exc):
      raise
    _require(controller.selector.state.read_bytes() == journal and controller.active.stat().st_ino == active,
             "platform refusal changed the active path or selection journal")
    return str(exc)
  raise BenchError("the selector accepted inadequate platform evidence")


def _admission(root: Path, bundles: dict, verified: dict, signature: bytes) -> dict:
  bootstub_digest = verified["bootstub_sha256"]
  signature_digest = verified["app_signature_sha256"]
  other = signature[:-1] + bytes((signature[-1] ^ 1,))

  def observation(**updates):
    sample = InstalledPlatform(time.monotonic(), BOOT_SCOPE, "19.9", True, "application", signature, bootstub_digest)
    return replace(sample, **updates)

  sample = observation()

  def guard():
    verify_installed_platform(sample, now=time.monotonic(), boot_scope=BOOT_SCOPE, expected_signature_sha256=signature_digest,
                              expected_bootstub_sha256=bootstub_digest)

  def parked():
    return HandoffStatus(True, True, time.monotonic())

  controller = DirectoryHandoff.create(root, BASELINE, bundles, parked, platform_guard=guard)
  controller.check_boot(lambda attempt, lease: None, build=BASELINE)
  rejected = {}
  freshness = "fresh platform evidence from this boot is required"
  mode = "the observed internal H7 is outside application mode"
  different = "the installed Panda application signature differs"
  bootstub = "the installed Panda bootstub identity is missing or differs"
  faults = {
    "missing_observation": (None, freshness), "previous_boot": (observation(boot_scope="previous-fixture-boot"), freshness),
    "stale": (observation(observed_at=time.monotonic() - 60), freshness), "future": (observation(observed_at=time.monotonic() + 600), freshness),
    "wrong_agnos": (observation(agnos_version="fixture-other-version"), "the observed AGNOS version differs from the selected bundle"),
    "external_panda": (observation(internal_h7=False), mode), "bootstub_mode": (observation(mode="bootstub"), mode),
    "dfu_mode": (observation(mode="dfu"), mode),
    "signature_prefix_only": (observation(app_signature=signature[:8]), "the full installed Panda signature is required"),
    "same_prefix_wrong_signature": (observation(app_signature=other), different),
    "missing_bootstub_identity": (observation(bootstub_sha256=None), bootstub),
    "wrong_bootstub_identity": (observation(bootstub_sha256="0" * 64), bootstub),
  }
  for name, (fault, expected) in faults.items():
    sample = fault
    rejected[name] = {operation: _refusal(controller, call, expected) for operation, call in (
      ("selection", lambda: controller.choose("ody-test")), ("before_exchange", controller.begin_boot),
    )}

  recoveries = {}
  for build in ("ody-test", "ody-next"):
    sample = observation()
    controller.choose(build)
    trial = controller.begin_boot()
    _require(trial.build == build, "the positive witness selected a different candidate")
    reserve = controller.rollback.stat().st_ino
    sample = observation(app_signature=other)
    confirmation = _refusal(controller, partial(controller.confirm_boot, trial), different)
    _require(controller.selector._read().attempt == trial.token, "the platform change erased the pending trial")
    unguarded = DirectoryHandoff(controller.root, BASELINE, bundles, parked)
    missing_guard = _refusal(unguarded, unguarded.begin_boot, "selector platform guard does not match the journal")
    controller = DirectoryHandoff(controller.root, BASELINE, bundles, parked, platform_guard=guard)
    pending = _refusal(controller, controller.begin_boot, different)
    sample = observation()
    restored, _ = controller.check_boot(lambda attempt, lease: None)
    _require(restored.build == BASELINE and controller.active.stat().st_ino == reserve,
             "recovery with fresh platform evidence did not restore reserved Kennesaw")
    recoveries[build] = {"confirmation_refused": confirmation, "recovery_refused_without_match": pending,
                         "reopened_without_observer_refused": missing_guard,
                         "reserved_kennesaw_restored_with_fresh_match": True}

  def observe_staging():
    nonlocal sample
    if any(controller.root.glob("exchange-*")):
      sample = observation(app_signature=other)
    guard()

  sample = observation()
  controller.choose("ody-test")
  original = controller.active.stat().st_ino
  controller = DirectoryHandoff(controller.root, BASELINE, bundles, parked, platform_guard=observe_staging)
  try:
    controller.begin_boot()
  except BenchError as exc:
    if str(exc) != different:
      raise
    pending = controller.selector._read()
    _require(pending.build == "ody-test" and pending.attempt is not None and controller.active.stat().st_ino == original,
             "the late platform mismatch did not preserve the active baseline with a pending trial")
  else:
    raise BenchError("the late platform mismatch did not prevent the app exchange")
  sample = observation()
  controller = DirectoryHandoff(controller.root, BASELINE, bundles, parked, platform_guard=guard)
  restored, _ = controller.check_boot(lambda attempt, lease: None)
  _require(restored.build == BASELINE and controller.active.stat().st_ino == original,
           "the staged but unexchanged trial did not return to the original Kennesaw app")
  return {"pre_exchange_refusals": rejected, "pending_trial_recoveries": recoveries,
          "after_staging_mismatch_preserved_active_kennesaw": True}


def run(checkouts: Path) -> dict:
  with TemporaryDirectory(prefix="rp75-platform-admission-") as scratch:
    root = Path(scratch)
    bundles, observations = {}, {}
    for build, revision in REVISIONS.items():
      checkout = checkouts / build
      bundle, inventory = _source_bundle(checkout, root / build, revision)
      _, signature, _ = _signed_parts((bundle.root / PANDA_APP).read_bytes())
      source = _git(checkout, "show", f"{revision}:{PANDAD}")
      observations[build] = {"revision": revision, "pandad_sha256": hashlib.sha256(source).hexdigest(),
                             "stock_startup_fixture_requests": _stock_results(source, signature)}
      bundles[build] = bundle
      if build == BASELINE:
        verified = inventory["panda_firmware"]
        expected_signature = signature
      else:
        _require(inventory["panda_firmware"] == verified, "the candidate does not share the verified baseline firmware")
    return {"scope": "exact stock Panda decisions with inert endpoints and verified signed bench artifacts",
            "builds": observations, "verified_bench_firmware": verified,
            "selection_admission": _admission(root, bundles, verified, expected_signature)}


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("checkouts", type=Path, help="parent of the three exact worktrees with built bench Panda files")
  args = parser.parse_args()
  try:
    _require_bench()
    print(json.dumps(run(args.checkouts.resolve()), indent=2, sort_keys=True))
  except (BenchError, InventoryError, OSError) as exc:
    parser.exit(1, f"Panda admission bench failed: {exc}\n")


if __name__ == "__main__":
  main()
