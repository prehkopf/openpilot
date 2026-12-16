import json
import os
import select
import signal
import subprocess
import sys
import traceback

import pytest

from tools.ody.offline_switch import app_exchange
from tools.ody.offline_switch.test_app_exchange import BASELINE, NEXT_BUILD, TEST_BUILD, assert_active, reopen
from tools.ody.offline_switch.test_app_exchange import handoff_fs as handoff_fs


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="requires Linux flock and process lifetime semantics")
CHILD = """
import os
import sys

lease, release, ready = map(int, sys.argv[1:])
os.fstat(lease)
os.write(ready, f'{os.getpid()}\\n'.encode())
os.close(ready)
os.read(release, 1)
"""


@pytest.mark.skipif(not hasattr(os, "pidfd_open"), reason="requires a pidfd for the owned test child")
def test_inherited_runtime_lease_survives_supervisor_sigkill(handoff_fs):
  handoff, bundles, _, _ = handoff_fs
  release_read, release_write = os.pipe()
  ready_read, ready_write = os.pipe()
  supervisor = os.fork()
  if supervisor == 0:
    os.close(release_write)
    os.close(ready_read)

    def wait_for_child(attempt, descriptor):
      args = [sys.executable, "-B", "-c", CHILD, str(descriptor), str(release_read), str(ready_write)]
      child = subprocess.Popen(args, pass_fds=(descriptor, release_read, ready_write))
      os.close(release_read)
      os.close(ready_write)
      return child.wait(timeout=15)

    try:
      reopen(handoff_fs).check_boot(wait_for_child, build=TEST_BUILD)
    except BaseException:
      traceback.print_exc()
      os._exit(71)
    os._exit(72)

  os.close(release_read)
  os.close(ready_write)
  child_pidfd = None
  reaped = False
  try:
    assert select.select([ready_read], [], [], 5)[0], "fixture child never announced readiness"
    child_pid = int(os.read(ready_read, 64).strip())
    child_pidfd = os.pidfd_open(child_pid)
    assert_active(handoff_fs, TEST_BUILD)
    os.kill(supervisor, signal.SIGKILL)
    _, outcome = os.waitpid(supervisor, 0)
    reaped = True
    assert os.waitstatus_to_exitcode(outcome) == -signal.SIGKILL
    assert not select.select([child_pidfd], [], [], 0)[0], "fixture child exited with its supervisor"

    pending = json.loads((handoff.root / "selection.json").read_text())
    assert pending["build"] == TEST_BUILD and pending["attempt"]
    with pytest.raises(app_exchange.BenchError, match="runtime.lock"):
      reopen(handoff_fs).choose(NEXT_BUILD)
    with pytest.raises(app_exchange.BenchError, match="runtime.lock"):
      reopen(handoff_fs).begin_boot()
    assert_active(handoff_fs, TEST_BUILD)

    os.close(release_write)
    release_write = None
    assert select.select([child_pidfd], [], [], 5)[0], "fixture child did not release the lease"
    recovered = reopen(handoff_fs).begin_boot()
    assert (recovered.build, recovered.revision) == (BASELINE, bundles[BASELINE].revision)
    assert recovered.token != pending["attempt"]
    reopen(handoff_fs).confirm_boot(recovered)
    assert_active(handoff_fs, BASELINE)
  finally:
    if release_write is not None:
      os.close(release_write)
    os.close(ready_read)
    if not reaped:
      os.kill(supervisor, signal.SIGKILL)
      os.waitpid(supervisor, 0)
    if child_pidfd is not None:
      select.select([child_pidfd], [], [], 5)
      os.close(child_pidfd)


def test_runtime_check_holds_all_cooperating_locks_until_confirmation(handoff_fs):
  import fcntl

  handoff, bundles, _, _ = handoff_fs

  def check(attempt, descriptor):
    assert (attempt.build, attempt.revision) == (TEST_BUILD, bundles[TEST_BUILD].revision)
    assert os.fstat(descriptor).st_ino == handoff.runtime_lock.stat().st_ino
    assert_active(handoff_fs, TEST_BUILD)
    for lock in (handoff.runtime_lock, handoff.updater_lock, handoff.root / "handoff.lock"):
      with lock.open("a+b") as contender, pytest.raises(BlockingIOError):
        fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return "checked the active app"

  attempt, result = handoff.check_boot(check, build=TEST_BUILD)
  assert attempt.build == TEST_BUILD
  assert result == "checked the active app"
  reopen(handoff_fs).choose(NEXT_BUILD)


def test_failed_runtime_check_keeps_trial_pending_for_baseline_recovery(handoff_fs):
  handoff, _, _, _ = handoff_fs
  checked = []

  def check(attempt, descriptor):
    checked.append(attempt)
    raise RuntimeError("synthetic readiness failure")

  with pytest.raises(RuntimeError, match="synthetic readiness failure"):
    handoff.check_boot(check, build=TEST_BUILD)
  assert_active(handoff_fs, TEST_BUILD)
  with pytest.raises(app_exchange.BenchError, match="pending handoff"):
    reopen(handoff_fs).choose(NEXT_BUILD)

  recovered = reopen(handoff_fs).begin_boot()
  assert recovered.build == BASELINE
  assert recovered.token != checked[0].token
  reopen(handoff_fs).confirm_boot(recovered)
  assert_active(handoff_fs, BASELINE)
