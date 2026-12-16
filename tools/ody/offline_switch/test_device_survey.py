import json
import os
import select
import subprocess
import sys
from pathlib import Path

import pytest

from tools.ody.offline_switch import device_survey as survey


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="requires Linux proc and nonblocking file semantics")
MOUNT = b"2 1 0:1 / / rw - ext4 /dev/test rw\n"
STAGE_MOUNT = b"8 2 0:8 / /data/safe_staging/merged rw - overlay overlay rw\n"


def _fake_process(proc, system, pid, cmdline, *, namespace=True, comm=b"python3.11"):
  path = proc / str(pid)
  (path / "ns").mkdir(parents=True)
  if namespace:
    (path / "ns/mnt").symlink_to("mnt:[900]")
  (path / "root").symlink_to(system, target_is_directory=True)
  (path / "stat").write_text(f"{pid} (fixture) S 50 60 70" + " 0" * 15 + " 10000\n")
  (path / "cmdline").write_bytes(cmdline)
  (path / "comm").write_bytes(comm + b"\n")
  (path / "mountinfo").write_bytes(MOUNT + STAGE_MOUNT)
  return path


def test_snapshot_redacts_values_and_reports_known_process_views(tmp_path, monkeypatch):
  system = tmp_path / "system"
  params = system / survey.PARAMS
  persist = system / survey.PERSIST
  staging = system / survey.STAGING
  app = system / survey.APP
  proc = tmp_path / "proc"
  for path in (params, persist, staging / "finalized", app, proc / "self"):
    path.mkdir(parents=True)
  (system / "VERSION").write_text("19.9\n")
  (params / "DongleId").write_text("synthetic-device-id")
  (persist / "dongle_id").write_text("synthetic-device-id\n")
  for path in (persist / "id_ecdsa", persist / "id_ecdsa.pub"):
    path.touch()
    os.truncate(path, 1)
  (params / "UpdaterTargetRemote").write_text("https://example.invalid/redacted-origin-fixture")
  (params / "UpdaterTargetBranch").write_text("ody-dev")
  (params / "DisableUpdates").write_bytes(b"1")
  (staging / "finalized/.overlay_consistent").touch()
  (proc / "self/mountinfo").write_bytes(MOUNT)
  _fake_process(proc, system, 123, b"/usr/bin/python3.11\0-B\0-m\0openpilot.system.athena.manage_athenad\0synthetic-arg\0")
  _fake_process(proc, system, 124, b"updated\0", namespace=False)
  _fake_process(proc, system, 125, b"/bin/other\0./manager.py\0")

  values = iter((survey.KENNESAW + b"\n", b"ody-dev\n", survey.ORIGIN + b"\0", survey.ORIGIN + b"\n"))
  monkeypatch.setattr(survey, "_command", lambda *args, **kwargs: next(values))
  read = survey._read

  def guarded_read(path, limit=4096):
    assert path.name not in ("id_ecdsa", "id_ecdsa.pub", "id_rsa", "id_rsa.pub")
    return read(path, limit)

  monkeypatch.setattr(survey, "_read", guarded_read)
  before = {path.relative_to(tmp_path) for path in tmp_path.rglob("*")}
  snapshot = survey.snapshot(system, proc)
  assert {path.relative_to(tmp_path) for path in tmp_path.rglob("*")} == before
  assert all(state == "match" for state in snapshot["application"].values())
  assert snapshot["platform"] == {"agnos_19_9": "match", "agnos_version": "19.9", "boot_slot": None}
  assert snapshot["params_directory_preserved_during_reads"]
  assert snapshot["data_storage"]["available_bytes"] > 0
  assert snapshot["registration"] == {"cached_and_persisted_identity": "match", "registration_material_metadata": "nonempty_pair_present"}
  assert snapshot["updater"]["saved_remote"] == "conflict"
  assert snapshot["updater"]["saved_branch"] == "match"
  assert snapshot["updater"]["updates_disabled"] == "true"
  assert snapshot["updater"]["finalized_marker"] == "empty_file"
  assert snapshot["updater"]["observer_staging_mount"] == "absent_in_this_namespace"
  athena, updater = snapshot["processes"]["identified_services"]
  assert athena == {"role": "athena_manager", "pid": 123, "parent": 50, "group": 60, "session": 70,
                    "mount_namespace": "mnt:[900]", "default_app_directory": "match", "default_params_root": "match",
                    "default_staging_mount": "present"}
  assert updater["mount_namespace"] is None and updater["role"] == "updater"
  text = json.dumps(snapshot)
  assert all(value not in text for value in ("synthetic-device-id", "redacted-origin-fixture", "synthetic-arg", "id_ecdsa"))


@pytest.mark.parametrize(("cached", "factory", "expected"), [
  (None, None, "absent"), (b"fixture", None, "cached_only"), (None, b"fixture\n", "persisted_only"),
  (b"fixture", b"different-fixture", "conflict"), (b"UnregisteredDevice", b"fixture", "unregistered"),
])
def test_registration_presence_and_conflicts(tmp_path, cached, factory, expected):
  params, persist = tmp_path / "params", tmp_path / "persist"
  params.mkdir()
  persist.mkdir()
  for path, value in ((params / "DongleId", cached), (persist / "dongle_id", factory)):
    if value is not None:
      path.write_bytes(value)
  assert survey._registration(params, persist)["cached_and_persisted_identity"] == expected


def test_fifo_symlink_and_ambiguous_mount_rows_are_unavailable(tmp_path):
  os.mkfifo(tmp_path / "DongleId")
  (tmp_path / "UpdaterTargetRemote").symlink_to("DongleId")
  assert survey._checked_read(tmp_path / "DongleId") == (None, False)
  assert survey._saved_remote(tmp_path / "UpdaterTargetRemote") == "unavailable"
  (tmp_path / "empty-remote").touch()
  assert survey._saved_remote(tmp_path / "empty-remote") == "absent"
  (tmp_path / "mountinfo").write_bytes(MOUNT + b"malformed\n")
  assert survey._mount_state(tmp_path / "mountinfo") == "unavailable"


def test_process_changed_between_reads_is_not_attributed(tmp_path, monkeypatch):
  proc, system = tmp_path / "proc", tmp_path / "system"
  path = _fake_process(proc, system, 25, b"updated\0")
  first = survey._proc_stat(path / "stat")
  assert first == (50, 60, 70, 10000)
  states = iter((first, (50, 60, 70, 10001)))
  monkeypatch.setattr(survey, "_proc_stat", lambda p: next(states))
  assert survey._processes(proc, system) == {"identified_services": [], "unreadable_or_changed_processes": 1}


def test_params_retarget_suppresses_settings_classification(tmp_path, monkeypatch):
  params = tmp_path / survey.PARAMS
  params.parent.mkdir(parents=True)
  first, second = tmp_path / "first", tmp_path / "second"
  first.mkdir()
  second.mkdir()
  params.symlink_to(first, target_is_directory=True)
  (first / "DisableUpdates").write_bytes(b"1")
  (second / "UpdaterTargetBranch").write_bytes(b"ody-dev")
  proc = tmp_path / "proc"
  proc.mkdir()

  def retarget(*args):
    params.unlink()
    params.symlink_to(second, target_is_directory=True)
    return {"cached_and_persisted_identity": "match", "registration_material_metadata": "absent"}

  monkeypatch.setattr(survey, "_registration", retarget)
  report = survey.snapshot(tmp_path, proc)
  assert not report["params_directory_preserved_during_reads"]
  assert report["registration"]["cached_and_persisted_identity"] == "unavailable"
  assert report["updater"]["saved_branch"] == report["updater"]["saved_remote"] == report["updater"]["updates_disabled"] == "unavailable"


def test_live_entry_refuses_off_device_execution():
  if Path("/AGNOS").exists():
    pytest.skip("this negative control requires a PC")
  result = subprocess.run([sys.executable, "-B", survey.__file__, "--device-snapshot"], capture_output=True, text=True, timeout=10, check=False)
  assert result.returncode == 1 and not result.stdout
  assert "approved AGNOS device" in result.stderr


def test_live_process_namespace_metadata(tmp_path):
  with subprocess.Popen(["updated", "-B", "-c", "print('ready', flush=True); input()"], executable=sys.executable,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, start_new_session=True) as updater:
    try:
      assert select.select([updater.stdout], [], [], 5)[0]
      assert updater.stdout.readline().strip() == "ready"
      proc = tmp_path / "proc"
      proc.mkdir()
      (proc / str(updater.pid)).symlink_to(Path("/proc") / str(updater.pid), target_is_directory=True)
      result = survey._processes(proc, tmp_path)
      row = next(item for item in result["identified_services"] if item["pid"] == updater.pid)
      assert row["role"] == "updater" and row["parent"] == os.getpid()
      assert row["group"] == row["session"] == updater.pid
      assert row["mount_namespace"] == Path("/proc/self/ns/mnt").readlink().as_posix()
      assert row["default_params_root"] == "unavailable"
      assert row["default_staging_mount"] in ("present", "absent_in_this_namespace")
    finally:
      updater.terminate()
      updater.wait(timeout=10)


def test_real_git_observer_reports_repo_rewrite_without_writing(tmp_path):
  def git(*args):
    return subprocess.check_output(["git", *args], cwd=tmp_path, env=survey.ENV)

  git("init", "-q", "-b", "ody-dev")
  git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-q", "--allow-empty", "-m", "Fixture")
  git("remote", "add", "origin", survey.ORIGIN.decode())
  git("config", "url.https://example.invalid/fixture.insteadOf", survey.ORIGIN.decode())
  config = (tmp_path / ".git/config").read_bytes()
  assert survey._git_identity(tmp_path) == {"kennesaw_commit": "conflict", "kennesaw_branch": "match",
                                             "configured_fork_origin": "match", "effective_fork_origin_with_repo_config": "conflict"}
  assert (tmp_path / ".git/config").read_bytes() == config
