"""RP-15: the updater shows 'downloading NN%' while git fetch receives objects. A failed fetch must behave exactly as before."""
import os
import subprocess
import sys

import pytest

from openpilot.system.updated import updated
from openpilot.system.updated.updated import (FetchProgressReporter, Updater, parse_fetch_progress, run, run_with_progress)

# what `git fetch --progress` writes to a pipe: phases rewrite one line with \r, the last update of a phase ends in \n
GIT_STDERR = "".join([
  "remote: Enumerating objects: 30, done.\n",
  "remote: Counting objects: 100% (30/30), done.\n",
  "remote: Compressing objects:  50% (5/10)\rremote: Compressing objects: 100% (10/10), done.\n",
  "Receiving objects:   0% (0/30)\r",
  "Receiving objects:  45% (14/30), 1.20 MiB | 3.40 MiB/s\r",
  "Receiving objects: 100% (30/30), 2.00 MiB | 3.40 MiB/s, done.\n",
  "Resolving deltas:  50% (3/6)\rResolving deltas: 100% (6/6), done.\n",
  "From https://example.com/repo\n",
  " * branch            ody-test   -> FETCH_HEAD\n",
])


class FakeClock:
  def __init__(self):
    self.t = 100.0

  def __call__(self):
    return self.t


class FakeParams:
  def __init__(self, **v):
    self.v = v
    self.puts: list[tuple[str, object]] = []

  def get(self, k, *a, **kw):
    return self.v.get(k)

  def put(self, k, v, block=False):
    self.puts.append((k, v))

  def put_bool(self, k, v, block=False):
    self.puts.append((k, v))


def _fake_git(script: str, rc: int = 0) -> list[str]:
  """A child process that writes `script` to stderr (like git does) and exits with rc."""
  code = f"import sys; sys.stderr.write({script!r}); sys.stderr.flush(); sys.exit({rc})"
  return [sys.executable, "-c", code]


# ---- parser -----------------------------------------------------------------------------------------------------------

def test_parse_receiving_objects():
  assert parse_fetch_progress("Receiving objects:  45% (14/30), 1.20 MiB | 3.40 MiB/s") == 45
  assert parse_fetch_progress("Receiving objects:   0% (0/30)") == 0
  assert parse_fetch_progress("Receiving objects: 100% (30/30), 2.00 MiB | 3.40 MiB/s, done.") == 100
  assert parse_fetch_progress("Receiving objects:  7%") == 7


def test_parse_unpacking_objects():
  # fetches under 100 objects are unpacked, not indexed
  assert parse_fetch_progress("Unpacking objects:  45% (3/7)") == 45
  assert parse_fetch_progress("Unpacking objects: 100% (7/7), 1.20 KiB | 1.20 MiB/s, done.") == 100
  assert parse_fetch_progress("Unpacking objects:  10% (1/7)\rUnpacking objects:  60% (4/7)\r") == 60
  assert parse_fetch_progress("Unpacking objects: 150% (1/1)") is None


def test_parse_takes_the_last_update_in_a_chunk():
  assert parse_fetch_progress("Receiving objects:  10% (3/30)\rReceiving objects:  60% (18/30)\r") == 60


def test_parse_ignores_other_phases_and_garbage():
  assert parse_fetch_progress("") is None
  assert parse_fetch_progress("remote: Compressing objects:  50% (5/10)") is None
  assert parse_fetch_progress("Resolving deltas:  50% (3/6)") is None
  assert parse_fetch_progress("Receiving objects: lots") is None
  assert parse_fetch_progress("Receiving objects: 150% (1/1)") is None  # impossible value, not shown
  assert parse_fetch_progress("Receiving objects: 1000% (1/1)") is None


# ---- throttle ---------------------------------------------------------------------------------------------------------

def test_reporter_writes_at_most_once_per_second():
  clock = FakeClock()
  out: list[str] = []
  r = FetchProgressReporter(out.append, interval=1.0, clock=clock)
  r.update(1)                # first one goes out right away
  clock.t += 0.2
  r.update(2)                # too soon
  clock.t += 0.7
  r.update(3)                # 0.9 s since the last write, still too soon
  assert out == ["downloading 1%"]
  clock.t += 0.1
  r.update(4)                # exactly 1.0 s: allowed
  assert out == ["downloading 1%", "downloading 4%"]
  clock.t += 5
  r.update(4)                # unchanged value is not rewritten
  assert out == ["downloading 1%", "downloading 4%"]
  r.update(100)
  assert out[-1] == "downloading 100%"


def test_reporter_value_fits_the_card():
  out: list[str] = []
  FetchProgressReporter(out.append, interval=0, clock=FakeClock()).update(100)
  assert out == ["downloading 100%"] and len(out[0]) <= 17


# ---- run_with_progress against a fake process --------------------------------------------------------------------------

def test_run_with_progress_reports_percentages_and_keeps_the_log():
  seen: list[int] = []
  output = run_with_progress(_fake_git(GIT_STDERR), None, seen.append)
  assert seen == [0, 45, 100]
  # output still reaches the log; only the superseded in-place rewrites are gone
  assert "Receiving objects: 100% (30/30), 2.00 MiB | 3.40 MiB/s, done.\n" in output
  assert "remote: Compressing objects: 100% (10/10), done.\n" in output
  assert "Resolving deltas: 100% (6/6), done.\n" in output
  assert " * branch            ody-test   -> FETCH_HEAD\n" in output
  assert "45%" not in output and "\r" not in output


def test_run_with_progress_without_callback_matches_run_for_plain_output():
  cmd = _fake_git("hello\nworld\n")
  assert run_with_progress(cmd) == run(cmd) == "hello\nworld\n"


def test_run_with_progress_handles_chunks_split_anywhere(monkeypatch):
  # feed the child's output one byte at a time to prove \r handling and utf-8 decoding do not depend on chunk edges
  real_read = os.read
  monkeypatch.setattr(updated.os, "read", lambda fd, n: real_read(fd, 1))
  seen: list[int] = []
  output = run_with_progress(_fake_git("Receiving objects:  45% (1/2)\rReceiving objects: 100% (2/2), done.\nplain é text"), None, seen.append)
  assert seen == [45, 100]
  assert output == "Receiving objects: 100% (2/2), done.\nplain é text"


def test_run_with_progress_failure_matches_run():
  cmd = _fake_git("Receiving objects:  45% (14/30)\rfatal: early EOF\nfatal: fetch-pack: invalid index-pack output\n", rc=128)
  with pytest.raises(subprocess.CalledProcessError) as old:
    run(_fake_git("fatal: early EOF\nfatal: fetch-pack: invalid index-pack output\n", rc=128))
  seen: list[int] = []
  with pytest.raises(subprocess.CalledProcessError) as new:
    run_with_progress(cmd, None, seen.append)
  assert seen == [45]
  assert new.value.returncode == old.value.returncode == 128
  assert new.value.cmd == cmd
  assert isinstance(new.value.output, str)  # main() logs it and builds the failure text from it
  assert new.value.output == old.value.output


def test_progress_callback_failure_does_not_break_the_fetch():
  calls: list[int] = []

  def broken(pct):
    calls.append(pct)
    raise OSError("param write failed")

  output = run_with_progress(_fake_git(GIT_STDERR), None, broken)
  assert calls == [0]  # dropped after the first failure
  assert "Receiving objects: 100% (30/30)" in output


def test_run_with_progress_missing_binary_raises_like_run():
  with pytest.raises(FileNotFoundError):
    run_with_progress(["/nonexistent/definitely-not-git", "fetch"])
  with pytest.raises(FileNotFoundError):
    run(["/nonexistent/definitely-not-git", "fetch"])


# ---- a real fetch from a temporary local bare repo ---------------------------------------------------------------------

def _git(*args, cwd, env=None):
  return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()


@pytest.fixture
def git_env(tmp_path, monkeypatch):
  home = tmp_path / "home"
  home.mkdir()
  for k, v in {"HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_NAME": "t",
               "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
               "GIT_TERMINAL_PROMPT": "0"}.items():
    monkeypatch.setenv(k, v)


@pytest.fixture
def remote_and_clone(tmp_path, git_env):
  bare = tmp_path / "remote.git"
  work = tmp_path / "work"
  clone = tmp_path / "clone"
  _git("init", "-q", "--bare", "-b", "ody-test", str(bare), cwd=tmp_path)
  _git("init", "-q", "-b", "ody-test", str(work), cwd=tmp_path)
  for i in range(40):
    (work / f"f{i}.bin").write_bytes(os.urandom(4096))  # incompressible, so there is something to receive
  _git("add", ".", cwd=work)
  _git("commit", "-q", "-m", "one", cwd=work)
  _git("push", "-q", f"file://{bare}", "ody-test", cwd=work)
  _git("init", "-q", str(clone), cwd=tmp_path)
  _git("remote", "add", "origin", f"file://{bare}", cwd=clone)
  return bare, work, clone


def test_real_fetch_from_local_bare_repo(remote_and_clone):
  _, work, clone = remote_and_clone
  seen: list[int] = []
  # unpackLimit=1 makes git index the pack ("Receiving objects"); by default packs under 100 objects are unpacked silently
  cmd = ["git", "-c", "fetch.unpackLimit=1", "fetch", "--progress", "origin", "ody-test"]
  output = run_with_progress(cmd, str(clone), seen.append)
  assert _git("rev-parse", "FETCH_HEAD", cwd=clone) == _git("rev-parse", "HEAD", cwd=work)
  assert seen and seen[-1] == 100 and seen == sorted(seen)
  assert "Receiving objects: 100%" in output and "\r" not in output
  assert "FETCH_HEAD" in output  # git's normal summary still reaches the log


def test_unpacking_objects_is_reported_and_kept_like_receiving():
  # what git writes to a terminal for a fetch of fewer than 100 objects
  script = "Unpacking objects:   0% (0/7)\rUnpacking objects:  57% (4/7)\rUnpacking objects: 100% (7/7), 1.20 KiB | 1.20 MiB/s, done.\n"
  seen: list[int] = []
  output = run_with_progress(_fake_git(script), None, seen.append)
  assert seen == [0, 57, 100]
  assert output == "Unpacking objects: 100% (7/7), 1.20 KiB | 1.20 MiB/s, done.\n"


def test_real_small_fetch_still_works(remote_and_clone):
  # git's unpack-objects only prints progress to a terminal, so on a pipe a small fetch reports no percentage; it must be unaffected
  _, work, clone = remote_and_clone
  seen: list[int] = []
  output = run_with_progress(["git", "fetch", "--progress", "origin", "ody-test"], str(clone), seen.append)
  assert _git("rev-parse", "FETCH_HEAD", cwd=clone) == _git("rev-parse", "HEAD", cwd=work)
  assert seen == sorted(seen) and "\r" not in output
  assert "FETCH_HEAD" in output



def test_real_fetch_failure_raises_called_process_error(remote_and_clone):
  _, _, clone = remote_and_clone
  with pytest.raises(subprocess.CalledProcessError) as e:
    run_with_progress(["git", "fetch", "--progress", "origin", "no-such-branch"], str(clone), lambda pct: None)
  assert e.value.returncode == 128
  assert "couldn't find remote ref no-such-branch" in e.value.output
  with pytest.raises(subprocess.CalledProcessError) as old:
    run(["git", "fetch", "origin", "no-such-branch"], str(clone))
  assert old.value.returncode == e.value.returncode and old.value.output == e.value.output


# ---- Updater.fetch_update wiring --------------------------------------------------------------------------------------

@pytest.fixture
def fetch_env(monkeypatch):
  params = FakeParams()
  u = object.__new__(Updater)
  u.params = params
  calls: list[tuple] = []
  monkeypatch.setattr(Updater, "target_branch", "ody-test")
  monkeypatch.setattr(updated, "setup_git_options", lambda cwd: None)
  monkeypatch.setattr(updated, "set_consistent_flag", lambda consistent: None)
  monkeypatch.setattr(updated, "AGNOS", False)
  monkeypatch.setattr(updated, "finalize_update", lambda: calls.append(("finalize",)))
  monkeypatch.setattr(updated, "run", lambda cmd, cwd=None: calls.append(("run", cmd)) or "")
  return u, params, calls


def test_fetch_update_uses_progress_fetch_and_throttled_state(fetch_env, monkeypatch):
  u, params, calls = fetch_env

  def fake_fetch(cmd, cwd=None, on_progress=None):
    calls.append(("fetch", cmd, cwd))
    for pct in (3, 4, 5, 100):  # all within the same second: only the first may be written
      on_progress(pct)
    return "Receiving objects: 100% (30/30), done.\n"

  monkeypatch.setattr(updated, "run_with_progress", fake_fetch)
  u.fetch_update()
  assert ("fetch", ["git", "fetch", "--progress", "origin", "ody-test"], updated.OVERLAY_MERGED) in calls
  assert [v for k, v in params.puts if k == "UpdaterState"] == ["downloading...", "downloading 3%", "downloading...", "finalizing update..."]
  # the stale percentage is replaced as soon as the fetch returns, before checkout/clean/submodules
  monkeypatch.setattr(updated, "run", lambda cmd, cwd=None: params.puts.append(("run", cmd[1])) or "")
  params.puts.clear()
  u.fetch_update()
  seq = [v for k, v in params.puts if k in ("UpdaterState", "run")]
  assert seq.index("checkout") > seq.index("downloading...", seq.index("downloading 3%")) and len("downloading...") <= 16
  # the reset commands still run after the fetch, in order, and the update is finalized
  runs = [c[1] for c in calls if c[0] == "run"]
  assert ["git", "checkout", "--force", "--no-recurse-submodules", "-B", "ody-test", "FETCH_HEAD"] in runs
  assert calls[-1] == ("finalize",)


def test_fetch_update_failed_fetch_raises_on_the_existing_error_path(fetch_env, monkeypatch):
  u, params, calls = fetch_env

  def failing_fetch(cmd, cwd=None, on_progress=None):
    raise subprocess.CalledProcessError(128, cmd, output="fatal: unable to access remote\n")

  monkeypatch.setattr(updated, "run_with_progress", failing_fetch)
  with pytest.raises(subprocess.CalledProcessError) as e:
    u.fetch_update()
  assert e.value.returncode == 128 and e.value.output == "fatal: unable to access remote\n"
  assert ("finalize",) not in calls
  assert not any(c[0] == "run" and c[1][:2] == ["git", "checkout"] for c in calls)
  assert [v for k, v in params.puts if k == "UpdaterState"] == ["downloading..."]  # main() resets it to idle
