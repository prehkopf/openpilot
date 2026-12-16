"""Run a leased PC smoke process and require an identity-bound receipt."""

import contextlib
import hashlib
import io
import json
import os
import platform
import runpy
import select
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from bench import BenchError, BootAttempt


RUNTIME_MANIFEST = "rp75-runtime.json"
MAX_RECEIPT_BYTES = 4096
StoreIdentity = tuple[int, int]


@dataclass(frozen=True)
class SettingsStore:
  root: Path
  prefix: str

  @classmethod
  def for_build(cls, active: Path, build: str) -> "SettingsStore":
    return cls(active.parent.parent / "settings" / build, f"{active.parent.name}-{build}")

  @property
  def visible(self) -> Path:
    return self.root / self.prefix

  def environment(self) -> dict[str, str]:
    return {"PARAMS_ROOT": str(self.root), "OPENPILOT_PREFIX": self.prefix}

  def identity(self) -> StoreIdentity:
    try:
      if not self.root.is_absolute() or self.root.resolve(strict=True) != self.root:
        raise BenchError("settings root changed or resolves outside its expected path")
      target = self.visible.resolve(strict=True)
      info = target.stat()
    except (OSError, RuntimeError) as exc:
      raise BenchError("selected settings directory is unavailable") from exc
    if target.parent != self.root or not stat.S_ISDIR(info.st_mode):
      raise BenchError("selected settings directory is outside its build store or is not a directory")
    return info.st_dev, info.st_ino


def _read_receipt(handle: int, deadline: float) -> bytes:
  data = bytearray()
  while len(data) <= MAX_RECEIPT_BYTES:
    remaining = deadline - time.monotonic()
    if remaining <= 0 or not select.select([handle], [], [], remaining)[0]:
      raise BenchError("model readiness receipt timed out")
    chunk = os.read(handle, MAX_RECEIPT_BYTES + 1 - len(data))
    if not chunk:
      return bytes(data)
    data.extend(chunk)
  raise BenchError("model readiness receipt exceeds its size limit")


def _unique_members(pairs: list[tuple]) -> dict:
  values = dict(pairs)
  if len(values) != len(pairs):
    raise BenchError("duplicate model readiness receipt fields")
  return values


def verify_receipt(data: bytes, attempt: BootAttempt, manifest_digest: str, settings_identity: StoreIdentity) -> list[str]:
  try:
    receipt = json.loads(data, object_pairs_hook=_unique_members)
  except (UnicodeError, json.JSONDecodeError) as exc:
    raise BenchError("model readiness receipt is missing or malformed") from exc
  if not isinstance(receipt, dict) or receipt.keys() != {"build", "revision", "token", "manifest_sha256", "model_smoke", "settings_directory"}:
    raise BenchError("unexpected model readiness receipt schema")
  if (receipt["build"], receipt["revision"], receipt["token"], receipt["manifest_sha256"]) != (
    attempt.build, attempt.revision, attempt.token, manifest_digest,
  ):
    raise BenchError("model readiness receipt does not match the active trial and manifest")
  settings = receipt["settings_directory"]
  if not isinstance(settings, list) or not all(type(value) is int for value in settings) or settings != list(settings_identity):
    raise BenchError("model readiness receipt does not match the selected settings directory")
  results = receipt["model_smoke"]
  if not isinstance(results, list) or not all(isinstance(line, str) for line in results):
    raise BenchError("invalid model smoke output")
  for name in ("driver monitoring:", "driving model:"):
    if not any(line.startswith(name) and line.endswith("finite=True") for line in results):
      raise BenchError(f"missing successful {name.removesuffix(':')} smoke check")
  return results


def run_models(active: Path, attempt: BootAttempt, lease: int, manifest_digest: str, cache: Path, *,
               settings_identity: StoreIdentity, timeout: float = 180) -> list[str]:
  store = SettingsStore.for_build(active, attempt.build)
  if store.identity() != settings_identity:
    raise BenchError("selected settings directory changed before model readiness")
  imports = (active, *(active / name for name in ("opendbc_repo", "msgq_repo", "tinygrad_repo", "rednose_repo", "teleoprtc_repo")))
  env = dict(os.environ, **store.environment(), PYTHONPATH=os.pathsep.join(map(str, imports)), XDG_CACHE_HOME=str(cache))
  reader, writer = os.pipe()
  with os.fdopen(reader, "rb", buffering=0), os.fdopen(writer, "wb", buffering=0) as sender, tempfile.TemporaryFile() as log:
    child = subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve()), str(writer), attempt.token], cwd=active, env=env,
                             stdout=log, stderr=subprocess.STDOUT, pass_fds=(lease, writer))
    sender.close()
    deadline = time.monotonic() + timeout
    try:
      data = _read_receipt(reader, deadline)
      try:
        result = child.wait(timeout=max(0.0, deadline - time.monotonic()))
      except subprocess.TimeoutExpired:
        raise BenchError("model process did not exit before the readiness deadline") from None
      if result:
        log.seek(0)
        raise BenchError(f"model smoke process failed ({child.returncode})\n{log.read(4096).decode(errors='replace')}")
      outputs = verify_receipt(data, attempt, manifest_digest, settings_identity)
      if store.identity() != settings_identity:
        raise BenchError("selected settings directory changed after model readiness")
      return outputs
    finally:
      if child.poll() is None:
        child.kill()
        child.wait()


def _child(handle: int, token: str) -> None:
  if sys.platform != "linux" or platform.machine() != "x86_64" or Path("/AGNOS").exists():
    raise BenchError("leased smoke process requires an off-device Linux x86 bench")
  manifest = Path(RUNTIME_MANIFEST).read_bytes()
  identity = json.loads(manifest)
  store = SettingsStore.for_build(Path.cwd(), identity["build"])
  if any(os.environ.get(name) != value for name, value in store.environment().items()):
    raise BenchError("model process opened the wrong build settings environment")
  settings_identity = store.identity()
  output = io.StringIO()
  with contextlib.redirect_stdout(output):
    try:
      runpy.run_path("tools/ody/checks/model_e2e.py", run_name="__main__")
    except SystemExit as exc:
      if exc.code:
        print(output.getvalue(), file=sys.stderr)
        raise
  if store.identity() != settings_identity:
    raise BenchError("selected settings directory changed during model smoke")
  receipt = {"build": identity["build"], "revision": identity["revision"], "token": token, "settings_directory": settings_identity,
             "manifest_sha256": hashlib.sha256(manifest).hexdigest(), "model_smoke": output.getvalue().splitlines()}
  data = json.dumps(receipt).encode()
  if len(data) > MAX_RECEIPT_BYTES:
    raise BenchError("model readiness receipt exceeds its size limit")
  with os.fdopen(handle, "wb") as pipe:
    pipe.write(data)


if __name__ == "__main__":
  _child(int(sys.argv[1]), sys.argv[2])
