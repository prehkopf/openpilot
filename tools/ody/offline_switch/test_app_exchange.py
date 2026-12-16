import hashlib
import os
import stat
import sys
import time
import traceback
from dataclasses import replace

import pytest

from tools.ody.offline_switch import app_exchange, bench, powercut_guest


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="requires a Linux filesystem and renameat2")

BASELINE = "ody-dev"
TEST_BUILD = "ody-test"
NEXT_BUILD = "ody-next"
APP = "app/manager"
PLATFORM = {
  bench.AGNOS_MANIFEST: b"synthetic AGNOS 19.9 manifest",
  bench.PANDA_APP: b"synthetic signed panda app",
  bench.PANDA_BOOTSTUB: b"synthetic panda bootstub",
}


@pytest.fixture
def handoff_fs(tmp_path):
  sandbox = tmp_path / "sandbox"
  sandbox.mkdir()
  bundles = {}
  for build, revision in [(BASELINE, "1" * 40), (TEST_BUILD, "2" * 40), (NEXT_BUILD, "3" * 40)]:
    root = tmp_path / "sources" / build
    contents = PLATFORM | {APP: build.encode(), "app/assets/model": b"model bytes for " + build.encode()}
    for name, payload in contents.items():
      path = root / name
      path.parent.mkdir(parents=True, exist_ok=True)
      path.write_bytes(payload)
      path.chmod(0o750 if name == APP else 0o640)
    bundles[build] = bench.Bundle(root, revision, {name: hashlib.sha256(payload).hexdigest() for name, payload in contents.items()})

  gate = {}

  def status():
    return gate.get("status", app_exchange.HandoffStatus(True, True, time.monotonic()))

  handoff = app_exchange.DirectoryHandoff.create(sandbox, BASELINE, bundles, status)
  return handoff, bundles, status, gate


def reopen(handoff_fs):
  handoff, bundles, status, _ = handoff_fs
  return app_exchange.DirectoryHandoff(handoff.root, BASELINE, bundles, status)


def assert_artifacts(directory, bundle):
  for name in bundle.files:
    observed = directory / name
    expected = bundle.root / name
    assert observed.read_bytes() == expected.read_bytes()
    assert stat.S_IMODE(observed.stat().st_mode) == stat.S_IMODE(expected.stat().st_mode)


def assert_active(handoff_fs, build):
  handoff, bundles, _, _ = handoff_fs
  assert_artifacts(handoff.active, bundles[build])


@pytest.mark.parametrize("cut,active,second_intent,recovery_cut", [
  ("both-parents-synced", BASELINE, False, False),
  ("exchanged", NEXT_BUILD, False, False),
  ("receipt", TEST_BUILD, True, False),
  ("receipt", TEST_BUILD, True, True),
], ids=["lost-durable-exchange", "wrong-third-build", "wrong-pending-selection", "lost-baseline-fallback"])
def test_powercut_replay_rejects_the_wrong_active_or_pending_build(handoff_fs, cut, active, second_intent, recovery_cut):
  handoff, bundles, _, _ = handoff_fs
  if active != BASELINE:
    handoff.check_boot(lambda *_: None, build=active)
  handoff.choose(TEST_BUILD)
  handoff.selector.begin_boot()
  if second_intent:
    handoff.selector.begin_boot()
  journal = handoff.selector.state.read_bytes()
  modes = {name: {path: stat.S_IMODE((bundle.root / path).stat().st_mode) for path in bundle.files} for name, bundle in bundles.items()}

  with pytest.raises(AssertionError):
    powercut_guest._recover(handoff, modes, TEST_BUILD, cut, BASELINE, recovery_cut=recovery_cut)

  assert handoff.selector.state.read_bytes() == journal
  assert_active(handoff_fs, active)


@pytest.mark.parametrize("candidate", [TEST_BUILD, NEXT_BUILD])
def test_real_exchange_keeps_directory_inodes_and_payload_modes(handoff_fs, monkeypatch, candidate):
  handoff, bundles, _, _ = handoff_fs
  real_exchange = app_exchange._exchange
  exchanges = []

  def observe_exchange(active, replacement):
    original, staged = active.stat(), replacement.stat()
    assert original.st_dev == staged.st_dev
    assert original.st_ino != staged.st_ino
    real_exchange(active, replacement)
    assert active.stat().st_ino == staged.st_ino
    assert replacement.stat().st_ino == original.st_ino
    exchanges.append((original.st_ino, staged.st_ino))

  monkeypatch.setattr(app_exchange, "_exchange", observe_exchange)
  handoff.choose(candidate)
  attempt = reopen(handoff_fs).begin_boot()
  assert (attempt.build, attempt.revision) == (candidate, bundles[candidate].revision)
  assert_active(handoff_fs, candidate)
  reopen(handoff_fs).confirm_boot(attempt)

  reopen(handoff_fs).choose(BASELINE)
  recovered = reopen(handoff_fs).begin_boot()
  assert (recovered.build, recovered.revision) == (BASELINE, bundles[BASELINE].revision)
  assert_active(handoff_fs, BASELINE)
  reopen(handoff_fs).confirm_boot(recovered)
  assert len(exchanges) >= 2
  for bundle in bundles.values():
    bundle.verify()


@pytest.mark.parametrize("interruption", ["before", "after"])
def test_interrupted_real_exchange_restores_baseline_in_fresh_process(handoff_fs, interruption):
  handoff, bundles, _, _ = handoff_fs
  handoff.choose(TEST_BUILD)
  exchange = app_exchange._exchange
  initial_inode = handoff.active.stat().st_ino
  pid = os.fork()
  if pid == 0:
    def interrupt(active, replacement):
      if interruption == "after":
        exchange(active, replacement)
      os._exit(73)

    app_exchange._exchange = interrupt
    try:
      reopen(handoff_fs).begin_boot()
    except BaseException:
      traceback.print_exc()
    os._exit(74)

  _, outcome = os.waitpid(pid, 0)
  assert os.waitstatus_to_exitcode(outcome) == 73
  assert (handoff.active.stat().st_ino == initial_inode) is (interruption == "before")
  assert_active(handoff_fs, BASELINE if interruption == "before" else TEST_BUILD)
  (interrupted_copy,) = handoff.root.glob("exchange-*/app")
  assert_artifacts(interrupted_copy, bundles[TEST_BUILD if interruption == "before" else BASELINE])

  recovery = reopen(handoff_fs).begin_boot()
  assert (recovery.build, recovery.revision) == (BASELINE, bundles[BASELINE].revision)
  assert_active(handoff_fs, BASELINE)
  reopen(handoff_fs).confirm_boot(recovery)
  for bundle in bundles.values():
    bundle.verify()


def test_pending_trial_rejects_new_choice_and_stale_acknowledgements(handoff_fs):
  handoff, _, _, _ = handoff_fs
  handoff.choose(TEST_BUILD)
  attempt = handoff.begin_boot()

  with pytest.raises(app_exchange.BenchError):
    reopen(handoff_fs).choose(NEXT_BUILD)
  with pytest.raises(app_exchange.BenchError):
    reopen(handoff_fs).confirm_boot(replace(attempt, revision="4" * 40))
  assert_active(handoff_fs, TEST_BUILD)

  baseline = reopen(handoff_fs).begin_boot()
  assert baseline.build == BASELINE
  assert baseline.token != attempt.token
  with pytest.raises(app_exchange.BenchError):
    reopen(handoff_fs).confirm_boot(attempt)
  reopen(handoff_fs).confirm_boot(baseline)
  assert_active(handoff_fs, BASELINE)


@pytest.mark.parametrize("gate_name", ["moving", "app running", "stale", "missing"])
def test_invalid_gate_after_choice_leaves_baseline_active(handoff_fs, gate_name):
  handoff, _, _, gate = handoff_fs
  handoff.choose(TEST_BUILD)
  now = time.monotonic()
  gate["status"] = {
    "moving": app_exchange.HandoffStatus(False, True, now),
    "app running": app_exchange.HandoffStatus(True, False, now),
    "stale": app_exchange.HandoffStatus(True, True, now - 3600),
    "missing": None,
  }[gate_name]
  with pytest.raises(app_exchange.BenchError):
    reopen(handoff_fs).begin_boot()
  assert_active(handoff_fs, BASELINE)

  del gate["status"]
  assert reopen(handoff_fs).begin_boot().build == TEST_BUILD
  assert_active(handoff_fs, TEST_BUILD)


def test_updater_lock_and_finalized_overlay_block_choice(handoff_fs):
  import fcntl

  handoff, _, _, _ = handoff_fs
  with handoff.updater_lock.open("a+b") as updater:
    fcntl.flock(updater, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with pytest.raises(app_exchange.BenchError):
      reopen(handoff_fs).choose(TEST_BUILD)
  assert_active(handoff_fs, BASELINE)

  handoff.overlay_flag.parent.mkdir(exist_ok=True)
  handoff.overlay_flag.touch()
  with pytest.raises(app_exchange.BenchError):
    reopen(handoff_fs).choose(TEST_BUILD)
  assert_active(handoff_fs, BASELINE)


def test_loss_of_parked_evidence_blocks_pending_fallback(handoff_fs):
  handoff, _, _, gate = handoff_fs
  handoff.choose(TEST_BUILD)
  handoff.begin_boot()
  gate["status"] = app_exchange.HandoffStatus(False, True, time.monotonic())

  with pytest.raises(app_exchange.BenchError):
    reopen(handoff_fs).begin_boot()
  assert_active(handoff_fs, TEST_BUILD)

  del gate["status"]
  recovered = reopen(handoff_fs).begin_boot()
  assert recovered.build == BASELINE
  assert_active(handoff_fs, BASELINE)


def test_rechecks_parked_evidence_after_staging(handoff_fs, monkeypatch):
  handoff, _, _, gate = handoff_fs
  handoff.choose(TEST_BUILD)
  prepare = app_exchange._prepare_copy

  def prepare_then_lose_parked(bundle, replacement):
    prepare(bundle, replacement)
    gate["status"] = app_exchange.HandoffStatus(False, True, time.monotonic())

  with monkeypatch.context() as patch:
    patch.setattr(app_exchange, "_prepare_copy", prepare_then_lose_parked)
    with pytest.raises(app_exchange.BenchError, match="parked"):
      handoff.begin_boot()
  assert_active(handoff_fs, BASELINE)

  del gate["status"]
  recovered = reopen(handoff_fs).begin_boot()
  assert recovered.build == BASELINE
  reopen(handoff_fs).confirm_boot(recovered)


def test_exclusive_handoff_lock_blocks_second_writer(handoff_fs):
  import fcntl

  handoff, _, _, _ = handoff_fs
  handoff.choose(TEST_BUILD)
  with (handoff.root / "handoff.lock").open("a+b") as first_writer:
    fcntl.flock(first_writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with pytest.raises(app_exchange.BenchError, match="busy lock: handoff.lock"):
      reopen(handoff_fs).begin_boot()
  assert_active(handoff_fs, BASELINE)
  assert reopen(handoff_fs).begin_boot().build == TEST_BUILD


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_missing_or_corrupt_journal_leaves_pending_app_and_baseline_untouched(handoff_fs, damage):
  handoff, bundles, _, _ = handoff_fs
  handoff.choose(TEST_BUILD)
  attempt = handoff.begin_boot()
  journal = handoff.root / "selection.json"
  corrupt = b"{unfinished journal"
  if damage == "missing":
    journal.unlink()
  else:
    journal.write_bytes(corrupt)

  with pytest.raises(app_exchange.BenchError):
    reopen(handoff_fs).choose(BASELINE)
  with pytest.raises(app_exchange.BenchError):
    reopen(handoff_fs).begin_boot()
  with pytest.raises(app_exchange.BenchError):
    reopen(handoff_fs).confirm_boot(attempt)

  assert_active(handoff_fs, TEST_BUILD)
  bundles[BASELINE].verify()
  if damage == "missing":
    assert not journal.exists()
  else:
    assert journal.read_bytes() == corrupt
