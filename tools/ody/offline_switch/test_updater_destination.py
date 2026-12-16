import os
import sys

import pytest

from settings_native import scratch_store
from updater_bench import ORIGIN, DestinationRefused, _git, _setting_bytes, verify_update_destination


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="requires Linux Params file and namespace semantics")


def test_updater_admission_refuses_unsafe_settings_entry_types(tmp_path):
  fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
  key = "UpdaterTargetRemote"
  path = tmp_path / key
  try:
    assert _setting_bytes(fd, key) is None
    path.symlink_to("outside-store")
    with pytest.raises(DestinationRefused, match="cannot read UpdaterTargetRemote"):
      _setting_bytes(fd, key)
    path.unlink()
    os.mkfifo(path)
    with pytest.raises(DestinationRefused, match="invalid UpdaterTargetRemote"):
      _setting_bytes(fd, key)
  finally:
    os.close(fd)


@pytest.mark.skipif(os.getenv("RP75_TEST_OVERLAY") != "1", reason="requires the off-device isolated bench namespace")
def test_updater_admission_checks_saved_and_effective_destination(tmp_path, monkeypatch):
  import updater_bench

  session = tmp_path / "rp75-real-app-target-test"
  owner = session / "rp75-handoff-target-test"
  active = owner / "active"
  session.mkdir(mode=0o700)
  owner.mkdir(mode=0o700)
  active.mkdir()
  build = "ody-dev"
  _git(active, "init", "--quiet", "--initial-branch", build)
  _git(active, "-c", "user.name=RP75 fixture", "-c", "user.email=fixture@example.invalid", "commit", "--allow-empty", "-qm", "fixture")
  revision = _git(active, "rev-parse", "HEAD")
  monkeypatch.setattr(updater_bench, "REVISIONS", {build: revision})
  _git(active, "remote", "add", "origin", ORIGIN)
  store = scratch_store(active, build)
  (store.root / "params").mkdir(parents=True)
  store.visible.symlink_to("params")
  (store.visible / "UpdaterTargetBranch").write_bytes(build.encode())
  (store.visible / "UpdaterTargetRemote").write_bytes(ORIGIN.encode())
  (store.visible / "DisableUpdates").write_bytes(b"0")
  verify_update_destination(active, build, revision)

  remote = store.visible / "UpdaterTargetRemote"
  remote.write_bytes(b"")
  verify_update_destination(active, build, revision)
  for wrong in (b"https://github.com/brikowski/openpilot.git", ORIGIN.encode() + b"\n"):
    remote.write_bytes(wrong)
    with pytest.raises(DestinationRefused, match="UpdaterTargetRemote prevents updater admission"):
      verify_update_destination(active, build, revision)
  remote.write_bytes(ORIGIN.encode())

  key = "url.https://example.invalid/redirect.git.insteadOf"
  _git(active, "config", "--local", key, ORIGIN)
  with pytest.raises(DestinationRefused, match="configured or effective Git origin"):
    verify_update_destination(active, build, revision)
  _git(active, "config", "--local", "--unset", key)
  _git(active, "remote", "set-url", "--add", "origin", "https://example.invalid/alternate.git")
  with pytest.raises(DestinationRefused, match="configured or effective Git origin"):
    verify_update_destination(active, build, revision)
