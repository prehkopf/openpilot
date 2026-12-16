import hashlib
import os
import stat
from dataclasses import replace

import pytest

from tools.ody.offline_switch import bench


BASELINE = "ody-dev"
TEST_BUILD = "ody-test"
NEXT_BUILD = "ody-next"
APP = "app/manager"
PLATFORM = {
  bench.AGNOS_MANIFEST: b'{"agnos": "19.9"}',
  bench.PANDA_APP: b"synthetic signed panda app",
  bench.PANDA_BOOTSTUB: b"synthetic panda bootstub",
}


@pytest.fixture
def bench_fs(tmp_path):
  state_dir = tmp_path / "state"
  state_dir.mkdir()
  bundles = {}
  for build, revision in [(BASELINE, "1" * 40), (TEST_BUILD, "2" * 40), (NEXT_BUILD, "3" * 40)]:
    root = tmp_path / build
    files = PLATFORM | {APP: f"synthetic app for {build}".encode()}
    for path, payload in files.items():
      artifact = root / path
      artifact.parent.mkdir(parents=True, exist_ok=True)
      artifact.write_bytes(payload)
    bundles[build] = bench.Bundle(root, revision, {path: hashlib.sha256(payload).hexdigest() for path, payload in files.items()})
  return state_dir, bundles


def reopen(bench_fs):
  state_dir, bundles = bench_fs
  return bench.BenchSelector(state_dir, BASELINE, bundles)


def assert_boot(attempt, build, bench_fs):
  _, bundles = bench_fs
  assert (attempt.build, attempt.revision) == (build, bundles[build].revision)


def test_confirmed_builds_and_return_to_baseline_survive_reopen(bench_fs):
  baseline = reopen(bench_fs).begin_boot()
  assert_boot(baseline, BASELINE, bench_fs)
  reopen(bench_fs).confirm_boot(baseline)

  for build in (TEST_BUILD, NEXT_BUILD):
    reopen(bench_fs).choose(build)
    attempt = reopen(bench_fs).begin_boot()
    assert_boot(attempt, build, bench_fs)
    reopen(bench_fs).confirm_boot(attempt)

    again = reopen(bench_fs).begin_boot()
    assert_boot(again, build, bench_fs)
    assert again.token != attempt.token
    reopen(bench_fs).confirm_boot(again)

    reopen(bench_fs).choose(BASELINE)
    recovered = reopen(bench_fs).begin_boot()
    assert_boot(recovered, BASELINE, bench_fs)
    reopen(bench_fs).confirm_boot(recovered)


def test_unconfirmed_attempt_falls_back_on_reopen(bench_fs):
  reopen(bench_fs).choose(TEST_BUILD)
  failed = reopen(bench_fs).begin_boot()
  assert_boot(failed, TEST_BUILD, bench_fs)

  recovered = reopen(bench_fs).begin_boot()
  assert_boot(recovered, BASELINE, bench_fs)
  with pytest.raises(bench.BenchError, match="stale or mismatched"):
    reopen(bench_fs).confirm_boot(failed)
  reopen(bench_fs).confirm_boot(recovered)
  assert_boot(reopen(bench_fs).begin_boot(), BASELINE, bench_fs)


@pytest.mark.parametrize("field,value", [("token", "0" * 32), ("build", NEXT_BUILD), ("revision", "4" * 40)])
def test_wrong_confirmation_preserves_pending_state(bench_fs, field, value):
  selector = reopen(bench_fs)
  selector.choose(TEST_BUILD)
  attempt = selector.begin_boot()
  before = selector.state.read_bytes()

  with pytest.raises(bench.BenchError, match="stale or mismatched"):
    reopen(bench_fs).confirm_boot(replace(attempt, **{field: value}))
  assert selector.state.read_bytes() == before
  reopen(bench_fs).confirm_boot(attempt)
  with pytest.raises(bench.BenchError, match="stale or mismatched"):
    reopen(bench_fs).confirm_boot(attempt)
  assert_boot(reopen(bench_fs).begin_boot(), TEST_BUILD, bench_fs)


@pytest.mark.parametrize("damage,error", [("missing", "missing bundle files"), ("corrupt", "bundle digest mismatch")])
def test_bad_candidate_fails_selection_and_falls_back_if_already_selected(bench_fs, damage, error):
  _, bundles = bench_fs
  selector = reopen(bench_fs)
  selector.choose(TEST_BUILD)
  before = selector.state.read_bytes()
  artifact = bundles[TEST_BUILD].root / APP
  if damage == "missing":
    artifact.unlink()
  else:
    artifact.write_bytes(b"!" * artifact.stat().st_size)

  with pytest.raises(bench.BenchError, match=error):
    reopen(bench_fs).choose(TEST_BUILD)
  assert selector.state.read_bytes() == before
  assert_boot(reopen(bench_fs).begin_boot(), BASELINE, bench_fs)


def test_bad_baseline_stops_boot_even_with_verified_candidate(bench_fs):
  _, bundles = bench_fs
  selector = reopen(bench_fs)
  selector.choose(TEST_BUILD)
  before = selector.state.read_bytes()
  (bundles[BASELINE].root / APP).unlink()

  with pytest.raises(bench.BenchError, match="missing bundle files"):
    reopen(bench_fs).begin_boot()
  assert selector.state.read_bytes() == before


@pytest.mark.parametrize("path", [bench.AGNOS_MANIFEST, bench.PANDA_APP, bench.PANDA_BOOTSTUB])
def test_digest_valid_but_different_platform_is_rejected(bench_fs, path):
  _, bundles = bench_fs
  bundle = bundles[TEST_BUILD]
  payload = b"different platform artifact"
  (bundle.root / path).write_bytes(payload)
  bundles[TEST_BUILD] = replace(bundle, files=bundle.files | {path: hashlib.sha256(payload).hexdigest()})
  bundles[TEST_BUILD].verify()

  selector = reopen(bench_fs)
  with pytest.raises(bench.BenchError, match="platform differs from baseline"):
    selector.choose(TEST_BUILD)
  assert not selector.state.exists()


def test_unreadable_state_is_preserved(bench_fs):
  selector = reopen(bench_fs)
  selector.state.write_bytes(b'{"build":')

  with pytest.raises(bench.BenchError, match="selector state is unreadable"):
    reopen(bench_fs).choose(BASELINE)
  assert selector.state.read_bytes() == b'{"build":'


def test_failure_before_replace_leaves_old_selection(bench_fs, monkeypatch):
  selector = reopen(bench_fs)
  selector.choose(BASELINE)
  original = selector.state.read_bytes()

  def fail_replace(source, destination):
    assert source.parent == destination.parent == selector.state.parent
    raise OSError("interrupted before replace")

  with monkeypatch.context() as patch:
    patch.setattr(bench.os, "replace", fail_replace)
    with pytest.raises(OSError, match="interrupted before replace"):
      selector.choose(TEST_BUILD)

  assert selector.state.read_bytes() == original
  assert set(selector.state.parent.iterdir()) == {selector.state}
  assert_boot(reopen(bench_fs).begin_boot(), BASELINE, bench_fs)


@pytest.mark.skipif(os.name != "posix", reason="requires parent-directory fsync")
def test_failure_after_replace_consumes_trial_and_next_boot_uses_baseline(bench_fs, monkeypatch):
  selector = reopen(bench_fs)
  selector.choose(TEST_BUILD)
  original = selector.state.read_bytes()
  fsync = bench.os.fsync

  def fail_directory_fsync(fd):
    if stat.S_ISDIR(os.fstat(fd).st_mode):
      raise OSError("interrupted after replace")
    fsync(fd)

  with monkeypatch.context() as patch:
    patch.setattr(bench.os, "fsync", fail_directory_fsync)
    with pytest.raises(OSError, match="interrupted after replace"):
      selector.begin_boot()

  assert selector.state.read_bytes() != original
  assert set(selector.state.parent.iterdir()) == {selector.state}
  assert_boot(reopen(bench_fs).begin_boot(), BASELINE, bench_fs)
