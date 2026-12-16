"""Run a leased PC smoke process and require an identity-bound receipt."""

import contextlib
import hashlib
import io
import json
import os
import platform
import runpy
import select
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from bench import BenchError, BootAttempt


RUNTIME_MANIFEST = "rp75-runtime.json"
MAX_RECEIPT_BYTES = 4096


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


def verify_receipt(data: bytes, attempt: BootAttempt, manifest_digest: str) -> list[str]:
  try:
    receipt = json.loads(data, object_pairs_hook=_unique_members)
  except (UnicodeError, json.JSONDecodeError) as exc:
    raise BenchError("model readiness receipt is missing or malformed") from exc
  if not isinstance(receipt, dict) or receipt.keys() != {"build", "revision", "token", "manifest_sha256", "model_smoke"}:
    raise BenchError("unexpected model readiness receipt schema")
  if (receipt["build"], receipt["revision"], receipt["token"], receipt["manifest_sha256"]) != (
    attempt.build, attempt.revision, attempt.token, manifest_digest,
  ):
    raise BenchError("model readiness receipt does not match the active trial and manifest")
  results = receipt["model_smoke"]
  if not isinstance(results, list) or not all(isinstance(line, str) for line in results):
    raise BenchError("invalid model smoke output")
  for name in ("driver monitoring:", "driving model:"):
    if not any(line.startswith(name) and line.endswith("finite=True") for line in results):
      raise BenchError(f"missing successful {name.removesuffix(':')} smoke check")
  return results


def run_models(active: Path, attempt: BootAttempt, lease: int, manifest_digest: str, cache: Path, timeout: float = 180) -> list[str]:
  prefix = f"{active.parent.name}-{attempt.build}"
  imports = (active, *(active / name for name in ("opendbc_repo", "msgq_repo", "tinygrad_repo", "rednose_repo", "teleoprtc_repo")))
  env = dict(os.environ, OPENPILOT_PREFIX=prefix, PARAMS_ROOT=str(cache / "params"),
             PYTHONPATH=os.pathsep.join(map(str, imports)), XDG_CACHE_HOME=str(cache))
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
      return verify_receipt(data, attempt, manifest_digest)
    finally:
      if child.poll() is None:
        child.kill()
        child.wait()


def _child(handle: int, token: str) -> None:
  if sys.platform != "linux" or platform.machine() != "x86_64" or Path("/AGNOS").exists():
    raise BenchError("leased smoke process requires an off-device Linux x86 bench")
  manifest = Path(RUNTIME_MANIFEST).read_bytes()
  identity = json.loads(manifest)
  output = io.StringIO()
  with contextlib.redirect_stdout(output):
    try:
      runpy.run_path("tools/ody/checks/model_e2e.py", run_name="__main__")
    except SystemExit as exc:
      if exc.code:
        print(output.getvalue(), file=sys.stderr)
        raise
  receipt = {"build": identity["build"], "revision": identity["revision"], "token": token,
             "manifest_sha256": hashlib.sha256(manifest).hexdigest(), "model_smoke": output.getvalue().splitlines()}
  data = json.dumps(receipt).encode()
  if len(data) > MAX_RECEIPT_BYTES:
    raise BenchError("model readiness receipt exceeds its size limit")
  with os.fdopen(handle, "wb") as pipe:
    pipe.write(data)


if __name__ == "__main__":
  _child(int(sys.argv[1]), sys.argv[2])
