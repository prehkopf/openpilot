"""Exercise updater destination admission with each pin's native scratch Params."""

import json
import os
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from app_exchange import DirectoryHandoff
from bench import BenchError, BootAttempt
from managed_updater_bench import exercise_active
from settings_native import scratch_store
from updater_bench import ENV, ORIGIN, UPDATED, DestinationRefused, _git, _require_bench, verify_update_destination


REMOTE = "UpdaterTargetRemote"
BRANCH = "UpdaterTargetBranch"
DISABLED = "DisableUpdates"
OTHER_REMOTE = "https://example.invalid/rp75-fixture.git"


def _native_update(active: Path, build: str, key: str, value: str | None, *, observe: bool = False) -> str | None:
  store = scratch_store(active, build)
  imports = (active, active / "opendbc_repo", active / "msgq_repo")
  environment = dict(ENV, **store.environment(), PYTHONPATH=os.pathsep.join(map(str, imports)))
  command = [sys.executable, "-B", str(Path(__file__).resolve()), str(active), build]
  result = subprocess.run(command, env=environment, cwd=active, input=json.dumps([key, value, observe]), text=True,
                          capture_output=True, check=False, timeout=30)
  if result.returncode:
    raise BenchError(f"native destination fixture failed for {build} ({result.returncode})\n{result.stderr[-4096:]}")
  return json.loads(result.stdout)


def _child(active: Path, build: str) -> str | None:
  _require_bench()
  store = scratch_store(active, build)
  if any(os.environ.get(name) != value for name, value in store.environment().items()):
    raise BenchError("native destination fixture opened the wrong synthetic store")
  key, value, observe = json.load(sys.stdin)
  if key not in (BRANCH, REMOTE, DISABLED):
    raise BenchError("unexpected native destination fixture key")

  from openpilot.system.updated import updated

  if Path(updated.__file__).resolve() != active / UPDATED:
    raise BenchError("native destination fixture loaded the wrong updater")
  params = updated.Params()
  if Path(params.get_param_path()) != store.visible:
    raise BenchError("native Params resolved a different synthetic store")
  if value is None:
    params.remove(key)
  elif key == DISABLED:
    params.put_bool(key, value == "1", block=True)
  else:
    params.put(key, value, block=True)
  # Keep the fixture receipt independent of the selected updater's logging.
  if not observe:
    return None
  if key == DISABLED:
    return "disabled" if params.get_bool(key) else "enabled"
  if key == BRANCH:
    return "changed" if updated.Updater().target_branch == value else "unchanged"
  with TemporaryDirectory(prefix="rp75-origin-fixture-", dir=active.parent) as scratch:
    repo = Path(scratch)
    _git(repo, "init", "--quiet", "--template=")
    _git(repo, "remote", "add", "origin", ORIGIN)
    updated.Updater().apply_target_remote(str(repo))
    return "changed" if _git(repo, "remote", "get-url", "origin") == value else "unchanged"


def verify_destination_faults(controller: DirectoryHandoff, attempt: BootAttempt) -> dict:
  active, build, revision = controller.active, attempt.build, attempt.revision
  if controller.selector._read().attempt is not None:
    raise BenchError("destination faults require a confirmed scratch app")
  verify_update_destination(active, build, revision)
  store = scratch_store(active, build)
  identity = store.identity()
  journal = controller.selector.state.read_bytes()
  checks = ((BRANCH, "ody-test" if build == "ody-next" else "ody-next", "changed"),
            (REMOTE, OTHER_REMOTE, "changed" if build == "ody-next" else "unchanged"), (DISABLED, "1", "disabled"))
  report = {}

  def unexpected_start(_event: bytes) -> None:
    raise BenchError("updater reached startup with a disallowed destination fixture")

  for key, wrong, expected_stock in checks:
    path = store.visible / key
    previous = path.read_text() if path.is_file() else None
    try:
      stock = _native_update(active, build, key, wrong, observe=True)
      if stock != expected_stock:
        raise BenchError(f"stock destination behavior changed for {build} {key}")
      try:
        exercise_active(active, build, revision, unexpected_start)
      except DestinationRefused as exc:
        if not str(exc).startswith(f"{key} prevents updater admission"):
          raise
      else:
        raise BenchError(f"updater admitted the conflicting {key} setting")
      if controller.selector.state.read_bytes() != journal or store.identity() != identity or path.read_text() != wrong:
        raise BenchError("destination refusal changed the journal, settings directory or pending request")
    finally:
      _native_update(active, build, key, previous)
    verify_update_destination(active, build, revision)
    report[key] = {"stock_pc_behavior": stock, "start_refused": True, "pending_setting_preserved": True}
  return report


if __name__ == "__main__":
  active_path, selected_build = sys.argv[1:]
  with redirect_stdout(sys.stderr):
    outcome = _child(Path(active_path), selected_build)
  print(json.dumps(outcome))
