import errno
import hashlib
import os
import stat
import subprocess
import sys
import time
import traceback
from dataclasses import replace
from types import SimpleNamespace

import pytest

from sealed_storage import BenchError as StorageError, read_only_sealed, share_sealed_files, verify_private_copy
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


def test_guarded_journal_refuses_reopen_without_platform_observer(handoff_fs):
  legacy, bundles, status, _ = handoff_fs
  guarded = app_exchange.DirectoryHandoff.create(legacy.root.parent, BASELINE, bundles, status, platform_guard=lambda: None)
  guarded.choose(TEST_BUILD)
  assert guarded.begin_boot().build == TEST_BUILD
  journal = guarded.selector.state.read_bytes()
  active = guarded.active.stat().st_ino
  unguarded = app_exchange.DirectoryHandoff(guarded.root, BASELINE, bundles, status)
  with pytest.raises(app_exchange.BenchError, match="platform guard does not match the journal"):
    unguarded.begin_boot()
  assert guarded.selector.state.read_bytes() == journal
  assert guarded.active.stat().st_ino == active
  with pytest.raises(app_exchange.BenchError, match="platform guard does not match the journal"):
    app_exchange.DirectoryHandoff(legacy.root, BASELINE, bundles, status, platform_guard=lambda: None).begin_boot()
  assert guarded.begin_boot().build == BASELINE


def test_sealed_sharing_preserves_git_state_modes_and_private_copies(handoff_fs, tmp_path):
  _, bundles, _, _ = handoff_fs
  sealed = bundles[BASELINE].root.parent
  payload = b"Cold storage fixture" * 512
  paths = (".git/index", ".git/lfs/objects/immutable", "mode-sensitive")
  for name, bundle in bundles.items():
    files = dict(bundle.files)
    for relative in paths:
      path = bundle.root / relative
      path.parent.mkdir(parents=True, exist_ok=True)
      path.write_bytes(payload)
      path.chmod(0o750 if name == BASELINE and relative == "mode-sensitive" else 0o640)
      files[relative] = hashlib.sha256(payload).hexdigest()
    bundles[name] = replace(bundle, files=files)

  stats = share_sealed_files(sealed, bundles.values())
  assert stats["saved_bytes"] > 0
  first, second = bundles[BASELINE].root, bundles[TEST_BUILD].root
  assert (first / paths[0]).stat().st_ino != (second / paths[0]).stat().st_ino
  assert (first / paths[1]).stat().st_ino == (second / paths[1]).stat().st_ino
  assert (first / paths[2]).stat().st_ino != (second / paths[2]).stat().st_ino

  active = tmp_path / "private-copy"
  app_exchange._prepare_copy(bundles[BASELINE], active)
  verify_private_copy(active, bundles[BASELINE])
  with pytest.raises(StorageError, match="shares a file inode"):
    verify_private_copy(first, bundles[BASELINE])
  (active / paths[1]).write_bytes(b"fault in writable app")
  for bundle in bundles.values():
    bundle.verify()


def test_sealed_sharing_rejects_preexisting_alias(handoff_fs, tmp_path):
  _, bundles, _, _ = handoff_fs
  root = bundles[BASELINE].root
  external = tmp_path / "external"
  os.link(root / APP, external)
  with pytest.raises(StorageError, match="already has inode aliases"):
    share_sealed_files(root.parent, bundles.values())
  assert external.read_bytes() == BASELINE.encode()


@pytest.mark.skipif(os.getenv("RP75_TEST_OVERLAY") != "1", reason="requires an opted-in private Linux mount namespace")
def test_sealed_mount_blocks_writes_until_unmount(tmp_path):
  session = tmp_path / "rp75-real-app-test"
  session.mkdir(mode=0o700)
  sealed = session / "sealed"
  sealed.mkdir()
  sentinel = sealed / "shared"
  sentinel.write_bytes(b"sealed")
  with read_only_sealed(sealed):
    with pytest.raises(OSError) as blocked:
      sentinel.write_bytes(b"mutation")
    assert blocked.value.errno == errno.EROFS
    assert sentinel.read_bytes() == b"sealed"
  assert not sealed.is_mount()


def test_manifest_links_survive_candidate_and_reserved_fallback(handoff_fs):
  old, bundles, status, _ = handoff_fs
  links = {"entry": "app/manager", "app/current-assets": "assets", "app/current-model": "current-assets/model"}
  for name, bundle in bundles.items():
    for path, target in links.items():
      (bundle.root / path).symlink_to(target)
    bundles[name] = replace(bundle, links=links)
  handoff = app_exchange.DirectoryHandoff.create(old.root.parent, BASELINE, bundles, status)
  reserved = handoff.rollback.stat().st_ino
  handoff.choose(TEST_BUILD)
  trial = handoff.begin_boot()
  assert trial.build == TEST_BUILD
  assert (handoff.active / "entry").read_bytes() == TEST_BUILD.encode()
  assert (handoff.active / "app/current-model").read_bytes() == f"model bytes for {TEST_BUILD}".encode()
  (handoff.active / "entry").unlink()
  (handoff.active / "entry").symlink_to("app/./manager")
  with pytest.raises(app_exchange.BenchError, match="unexpected symlink"):
    handoff.confirm_boot(trial)

  recovered = app_exchange.DirectoryHandoff(handoff.root, BASELINE, bundles, status)
  attempt = recovered.begin_boot()
  assert attempt.build == BASELINE
  assert recovered.active.stat().st_ino == reserved
  recovered.confirm_boot(attempt)
  assert (recovered.active / "entry").read_bytes() == BASELINE.encode()
  assert {path: os.readlink(recovered.active / path) for path in links} == links


@pytest.mark.parametrize("target, sealed, diagnostic", [
  ("app/manager", None, "unexpected symlink"),
  ("app/./manager", "app/manager", "unexpected symlink"),
  ("/app/manager", "/app/manager", "unexpected symlink"),
  ("../ody-dev/app/manager", "../ody-dev/app/manager", "symlink leaves bundle"),
  ("missing", "missing", "unresolvable bundle symlink"),
  ("entry", "entry", "unresolvable bundle symlink"),
], ids=["undeclared", "retargeted", "absolute", "exit-and-return", "dangling", "cycle"])
def test_symlink_rejection(handoff_fs, target, sealed, diagnostic):
  _, bundles, _, _ = handoff_fs
  bundle = bundles[BASELINE]
  (bundle.root / "entry").symlink_to(target)
  linked = replace(bundle, links={} if sealed is None else {"entry": sealed})
  with pytest.raises(bench.BenchError, match=diagnostic):
    linked.verify()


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


def test_mount_appearing_during_staging_blocks_exchange_and_leaves_recovery(handoff_fs, monkeypatch, tmp_path):
  handoff, _, _, _ = handoff_fs
  mountinfo = tmp_path / "mountinfo"
  unrelated = f"1 0 0:1 / / rw - ext4 /dev/root rw\n2 1 0:2 / {handoff.root}-other rw - tmpfs none rw\n".encode()
  mountinfo.write_bytes(unrelated)
  monkeypatch.setattr(app_exchange, "MOUNTINFO", mountinfo)
  handoff.choose(TEST_BUILD)
  prepare = app_exchange._prepare_copy

  def prepare_then_mount(bundle, replacement):
    prepare(bundle, replacement)
    point = f"{handoff.root}/staging\\040area/merged"
    mountinfo.write_bytes(unrelated + f"3 1 0:3 / {point} rw shared:7 - overlay overlay rw\n".encode())

  with monkeypatch.context() as patch:
    patch.setattr(app_exchange, "_prepare_copy", prepare_then_mount)
    with pytest.raises(app_exchange.BenchError, match="mount remains"):
      handoff.begin_boot()

  assert_active(handoff_fs, BASELINE)
  mountinfo.write_bytes(unrelated)
  recovered, _ = reopen(handoff_fs).check_boot(lambda *_: None)
  assert recovered.build == BASELINE
  assert_active(handoff_fs, BASELINE)


@pytest.mark.parametrize("table", [None, b"", b"1 0 invalid record\n"])
def test_handoff_requires_a_readable_mount_table(handoff_fs, monkeypatch, tmp_path, table):
  handoff, _, _, _ = handoff_fs
  mountinfo = tmp_path / "mountinfo"
  if table is not None:
    mountinfo.write_bytes(table)
  monkeypatch.setattr(app_exchange, "MOUNTINFO", mountinfo)
  journal = handoff.selector.state.read_bytes()

  with pytest.raises(app_exchange.BenchError, match="handoff mount table"):
    handoff.choose(TEST_BUILD)

  assert handoff.selector.state.read_bytes() == journal
  assert_active(handoff_fs, BASELINE)


@pytest.mark.skipif(os.getenv("RP75_TEST_OVERLAY") != "1", reason="requires an opted-in private Linux mount namespace")
def test_idle_lock_and_no_finalized_update_do_not_override_real_overlay_mount(handoff_fs):
  assert os.readlink("/proc/self/ns/mnt") != os.readlink("/proc/1/ns/mnt"), "run in a private mount namespace"
  handoff, _, _, _ = handoff_fs
  merged, upper, work = (handoff.root / "update staging" / name for name in ("merged", "upper", "work"))
  for path in (merged, upper, work):
    path.mkdir(parents=True)
  opts = f"lowerdir={handoff.active},upperdir={upper},workdir={work}"
  subprocess.run(["mount", "-t", "overlay", "overlay", "-o", opts, str(merged)], check=True)
  try:
    assert (merged / APP).read_bytes() == BASELINE.encode()
    assert not handoff.overlay_flag.exists()
    with pytest.raises(app_exchange.BenchError, match="mount remains"):
      handoff.choose(TEST_BUILD)
    assert_active(handoff_fs, BASELINE)
  finally:
    subprocess.run(["umount", str(merged)], check=True)

  attempt, _ = handoff.check_boot(lambda *_: None, build=TEST_BUILD)
  assert attempt.build == TEST_BUILD
  assert_active(handoff_fs, TEST_BUILD)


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


def capacity_fixture(*, blocks=1024, inodes=4096):
  return SimpleNamespace(f_frsize=4096, f_bsize=4096, f_bavail=blocks, f_files=4096, f_favail=inodes)


@pytest.mark.parametrize("capacity,reason", [
  (capacity_fixture(blocks=64), "insufficient scratch space"),
  (capacity_fixture(inodes=app_exchange.JOURNAL_HEADROOM_INODES), "insufficient scratch inodes"),
])
def test_new_trial_preserves_journal_when_capacity_is_short(handoff_fs, monkeypatch, capacity, reason):
  handoff, _, _, _ = handoff_fs
  journal = handoff.selector.state.read_bytes()
  monkeypatch.setattr(app_exchange.os, "statvfs", lambda _path: capacity)

  with pytest.raises(app_exchange.BenchError, match=reason):
    handoff.choose(TEST_BUILD)

  assert handoff.selector.state.read_bytes() == journal
  assert_active(handoff_fs, BASELINE)


def test_pending_trial_reuses_protected_inode_with_room_only_for_journal(handoff_fs, monkeypatch):
  handoff, bundles, _, _ = handoff_fs
  handoff.choose(TEST_BUILD)
  handoff.begin_boot()
  protected = handoff.rollback.stat().st_ino
  monkeypatch.setattr(app_exchange.os, "statvfs", lambda _path: capacity_fixture(blocks=64))

  def forbid_copy(*_args):
    pytest.fail("recovery attempted another app copy")

  monkeypatch.setattr(app_exchange, "_prepare_copy", forbid_copy)
  recovered, _ = reopen(handoff_fs).check_boot(lambda *_: None)
  assert recovered.build == BASELINE
  assert handoff.active.stat().st_ino == protected
  assert_active(handoff_fs, BASELINE)
  assert_artifacts(handoff.rollback, bundles[TEST_BUILD])
  journal = handoff.selector.state.read_bytes()

  with pytest.raises(app_exchange.BenchError, match="insufficient scratch space"):
    reopen(handoff_fs).choose(NEXT_BUILD)

  assert handoff.selector.state.read_bytes() == journal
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
