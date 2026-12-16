"""Guest-side fault injection for the offline selector on a disposable ext4 disk."""

import argparse
import json
import os
import stat
import time
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import app_exchange
from app_exchange import DirectoryHandoff, HandoffStatus
from bench import BenchError, Bundle
from powercut_settings import NATIVE_LIBRARY, TIMERS, GuestSettings


BASELINE = "ody-dev"
CUTS = ("before-intent-replace", "intent-replaced", "intent-synced", "exchanged", "first-parent-synced", "both-parents-synced",
        "receipt", "confirmation-replaced", "confirmed")
SETTINGS_WRITTEN = {"receipt", "confirmation-replaced", "confirmed"}


def _cut(phase: str, build: str) -> None:
  print("RP75_CUT " + json.dumps({"phase": phase, "build": build}), flush=True)
  while True:
    time.sleep(1)


def _parked() -> HandoffStatus:
  return HandoffStatus(parked=True, runtime_stopped=True, observed_at=time.monotonic())


def _active_build(handoff: DirectoryHandoff, modes: dict) -> str:
  for name, sealed in handoff.bundles.items():
    try:
      replace(sealed, root=handoff.active).verify()
    except BenchError:
      continue
    if all(stat.S_IMODE((handoff.active / path).stat().st_mode) == mode for path, mode in modes[name].items()):
      return name
  raise BenchError("active app did not match a sealed file and mode inventory")


def _storage_pressure(handoff: DirectoryHandoff) -> dict[str, int]:
  capacity = os.statvfs(handoff.root)
  available = capacity.f_bavail * capacity.f_frsize
  free = capacity.f_bfree * capacity.f_frsize
  payload = (handoff.bundles[BASELINE].root / NATIVE_LIBRARY).stat().st_size
  if not app_exchange.JOURNAL_HEADROOM_BYTES <= available <= free < payload:
    raise BenchError(f"incorrect low-space fixture: {available} bytes available, {free} free, {payload} for the baseline native library")
  return {"available_bytes": available, "free_bytes": free, "baseline_native_library_bytes": payload}


def _fill_disposable_disk(handoff: DirectoryHandoff) -> None:
  capacity = os.statvfs(handoff.root)
  reserve = 768 * 1024
  fill = handoff.root.parent / "storage-pressure.fill"
  with fill.open("xb") as stream:
    os.posix_fallocate(stream.fileno(), 0, capacity.f_bavail * capacity.f_frsize - reserve)
    os.fsync(stream.fileno())
  app_exchange._sync_directory(fill.parent)
  _storage_pressure(handoff)


def _boot(handoff: DirectoryHandoff, modes: dict, expected: str, *, choose: bool = False,
          settings: GuestSettings | None = None, timer: int | None = None) -> None:
  def verify(attempt, _lease):
    assert attempt.build == expected and attempt.revision == handoff.bundles[expected].revision
    assert _active_build(handoff, modes) == expected
    if settings is not None:
      settings.probe(handoff.active, expected, expected=TIMERS[expected] if timer is None else timer)
  handoff.check_boot(verify, build=expected if choose else None)


def _inject(handoff: DirectoryHandoff, modes: dict, expected: str, cut: str, settings: GuestSettings, *, choose: bool,
            pressure: bool = False) -> None:
  syncing_exchange = False
  exchange_syncs = 0
  before_intent = False
  after_receipt = False
  real_exchange = app_exchange._exchange
  real_fsync = os.fsync
  real_replace = os.replace
  real_write = handoff.selector._write

  def replace(source, destination, *args, **kwargs):
    journal = Path(destination) == handoff.selector.state
    if journal and before_intent and cut == "before-intent-replace":
      _cut(cut, expected)
    real_replace(source, destination, *args, **kwargs)
    if journal and before_intent and cut == "intent-replaced":
      _cut(cut, expected)
    if journal and after_receipt and cut == "confirmation-replaced":
      _cut(cut, expected)

  def write(selection):
    nonlocal before_intent
    before_intent = selection.attempt is not None
    real_write(selection)
    if before_intent and cut == "intent-synced":
      _cut(cut, expected)
    before_intent = False

  def exchange(active, replacement):
    nonlocal syncing_exchange
    syncing_exchange = True
    try:
      real_exchange(active, replacement)
    finally:
      syncing_exchange = False

  def fsync(fd):
    nonlocal exchange_syncs
    if syncing_exchange and exchange_syncs == 0 and cut == "exchanged":
      _cut(cut, expected)
    real_fsync(fd)
    if syncing_exchange:
      exchange_syncs += 1
      if (exchange_syncs, cut) in ((1, "first-parent-synced"), (2, "both-parents-synced")):
        _cut(cut, expected)

  def verify(attempt, _lease):
    nonlocal after_receipt
    assert attempt.build == expected and _active_build(handoff, modes) == expected
    trial_timer = None if expected == BASELINE else TIMERS[expected] + 1
    settings.probe(handoff.active, expected, expected=TIMERS[expected], write=trial_timer)
    if cut == "receipt":
      if pressure:
        _fill_disposable_disk(handoff)
      _cut(cut, expected)
    after_receipt = True

  with ExitStack() as patches:
    patches.enter_context(patch.object(handoff.selector, "_write", write))
    patches.enter_context(patch.object(app_exchange, "_exchange", exchange))
    patches.enter_context(patch.object(os, "fsync", fsync))
    patches.enter_context(patch.object(os, "replace", replace))
    handoff.check_boot(verify, build=expected if choose else None)
  if cut == "confirmed":
    _cut(cut, expected)
  raise BenchError(f"fault checkpoint was not reached: {cut}")


def _recover(handoff: DirectoryHandoff, modes: dict, candidate: str, cut: str, prior: str, *, recovery_cut: bool,
             settings: GuestSettings | None = None, pressure: bool = False) -> dict:
  before = handoff.selector._read()
  active_before = _active_build(handoff, modes)
  journal = handoff.selector.state.read_bytes()
  if settings is not None:
    settings.require_closed()
  forbidden = DirectoryHandoff(handoff.root, BASELINE, handoff.bundles, lambda: None)

  def forbid_boot(*_args):
    raise AssertionError("boot ran without parked evidence")

  try:
    forbidden.check_boot(forbid_boot)
  except BenchError as exc:
    assert "fresh positive parked evidence" in str(exc)
  else:
    raise AssertionError("missing parked evidence was accepted")
  assert handoff.selector.state.read_bytes() == journal and _active_build(handoff, modes) == active_before
  if settings is not None:
    settings.require_closed()

  if recovery_cut:
    assert before.build == BASELINE and before.attempt and active_before == BASELINE
  elif cut == "before-intent-replace":
    assert before.build == candidate and before.attempt is None and active_before == prior
  elif cut == "intent-replaced":
    assert before.build == candidate and active_before == prior
  elif cut == "confirmed":
    assert before.build == candidate and before.attempt is None and active_before == candidate
  else:
    assert before.build == candidate
    assert before.attempt or cut == "confirmation-replaced"
    if cut == "intent-synced":
      assert active_before == prior
    elif cut in ("exchanged", "first-parent-synced"):
      assert active_before in (prior, candidate)
    else:
      assert active_before == candidate
  expected = BASELINE if before.attempt else candidate
  if pressure:
    assert expected == BASELINE
    protected = handoff.active if active_before == BASELINE else handoff.rollback
    protected_inode = protected.stat().st_ino
    capacity = _storage_pressure(handoff)
  timers = TIMERS.copy()
  if candidate != BASELINE and cut in SETTINGS_WRITTEN:
    timers[candidate] += 1
  if settings is not None:
    settings.snapshot(timers)
  _boot(handoff, modes, expected, settings=settings, timer=timers[expected])
  after = handoff.selector._read()
  assert after.attempt is None and after.build == expected and _active_build(handoff, modes) == expected
  for bundle in handoff.bundles.values():
    bundle.verify()
  result = {"active_after_replay": active_before, "selection_after_replay": before.build, "pending_after_replay": bool(before.attempt),
            "recovered": expected, "sealed_payloads_verified": True, "unsafe_recovery_refused": True}
  if settings is not None:
    result.update(settings_after_replay=settings.snapshot(timers), fixed_path_reader_matched=True, settings_alias_closed=True)
  if pressure:
    assert handoff.active.stat().st_ino == protected_inode
    result["storage_pressure"] = {"reused_protected_baseline": True, **capacity}
  return result


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("job", choices=("initialize", "cut", "cut-recovery", "verify", "verify-recovery"))
  parser.add_argument("candidate", choices=(BASELINE, "ody-test", "ody-next"))
  parser.add_argument("cut", choices=CUTS)
  parser.add_argument("prior", choices=(BASELINE, "ody-test", "ody-next"))
  parser.add_argument("capacity", choices=("standard", "low-space"))
  args = parser.parse_args()
  data, sealed = Path("/state"), Path("/rp75/sealed")
  manifest = json.loads((sealed / "bundles.json").read_text())
  bundles = {name: Bundle(sealed / name, entry["revision"], entry["files"], entry.get("links", {})) for name, entry in manifest.items()}
  modes = {name: entry["modes"] for name, entry in manifest.items()}
  settings = GuestSettings()
  if args.job == "initialize":
    handoff = DirectoryHandoff.create(data, BASELINE, bundles, _parked)
    settings.initialize(sealed)
    _boot(handoff, modes, BASELINE, settings=settings)
    print("RP75_INITIALIZED", flush=True)
    return
  handoff_path, = data.glob("rp75-handoff-*")
  handoff = DirectoryHandoff(handoff_path, BASELINE, bundles, _parked)
  if args.job == "cut":
    if args.prior != BASELINE:
      _boot(handoff, modes, args.prior, choose=True, settings=settings)
    _inject(handoff, modes, args.candidate, args.cut, settings, choose=True, pressure=args.capacity == "low-space")
  elif args.job == "cut-recovery":
    assert handoff.selector._read().attempt is not None
    _inject(handoff, modes, BASELINE, "receipt", settings, choose=False)
  else:
    result = _recover(handoff, modes, args.candidate, args.cut, args.prior, recovery_cut=args.job == "verify-recovery",
                      settings=settings, pressure=args.capacity == "low-space")
    result["kernel"] = os.uname().release
    print("RP75_RECOVERED " + json.dumps(result), flush=True)


if __name__ == "__main__":
  main()
