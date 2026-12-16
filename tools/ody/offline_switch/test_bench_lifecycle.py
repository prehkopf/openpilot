import hashlib
import json
import os
import platform
import sys
import time

import pytest

from tools.ody.offline_switch import bench_lifecycle


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="requires Linux pipe descriptors")

ATTEMPT = bench_lifecycle.BootAttempt("ody-test", "2" * 40, "a" * 32)
MANIFEST_DIGEST = "b" * 64
SMOKE = ["driver monitoring: 553 values finite=True", "driving model: 21 outputs finite=True"]


def receipt_bytes(**fields):
  receipt = {"build": ATTEMPT.build, "revision": ATTEMPT.revision, "token": ATTEMPT.token,
             "manifest_sha256": MANIFEST_DIGEST, "model_smoke": SMOKE}
  return json.dumps(receipt | fields).encode()


def read_from_closed_pipe(payload):
  reader, writer = os.pipe()
  with os.fdopen(reader, "rb", buffering=0), os.fdopen(writer, "wb", buffering=0) as sender:
    sender.write(payload)
    sender.close()
    return bench_lifecycle._read_receipt(reader, time.monotonic() + 2)


def test_valid_receipt_at_pipe_size_limit(monkeypatch):
  payload = receipt_bytes()
  monkeypatch.setattr(bench_lifecycle, "MAX_RECEIPT_BYTES", len(payload))

  received = read_from_closed_pipe(payload)

  assert received == payload
  assert bench_lifecycle.verify_receipt(received, ATTEMPT, MANIFEST_DIGEST) == SMOKE


def test_pipe_receipt_beyond_size_limit_is_rejected(monkeypatch):
  payload = receipt_bytes()
  monkeypatch.setattr(bench_lifecycle, "MAX_RECEIPT_BYTES", len(payload) - 1)

  with pytest.raises(bench_lifecycle.BenchError, match="exceeds its size limit"):
    read_from_closed_pipe(payload)


@pytest.mark.parametrize("payload", [b"", b'{"build": "ody-test",', b"not JSON"], ids=["early-eof", "partial-json", "invalid-json"])
def test_eof_without_a_valid_receipt_is_rejected(payload):
  received = read_from_closed_pipe(payload)

  with pytest.raises(bench_lifecycle.BenchError, match="missing or malformed"):
    bench_lifecycle.verify_receipt(received, ATTEMPT, MANIFEST_DIGEST)


def test_open_but_silent_pipe_writer_times_out():
  reader, writer = os.pipe()
  with os.fdopen(reader, "rb", buffering=0), os.fdopen(writer, "wb", buffering=0):
    with pytest.raises(bench_lifecycle.BenchError, match="timed out"):
      bench_lifecycle._read_receipt(reader, time.monotonic() + 0.05)


def test_duplicate_receipt_fields_do_not_override_identity():
  payload = b'{"build": "ody-dev",' + receipt_bytes()[1:]
  with pytest.raises(bench_lifecycle.BenchError, match="duplicate model readiness receipt fields"):
    bench_lifecycle.verify_receipt(payload, ATTEMPT, MANIFEST_DIGEST)


@pytest.mark.skipif(platform.machine() != "x86_64", reason="requires the Linux x86 smoke runner")
def test_leased_child_reports_identity_from_the_active_directory(tmp_path, monkeypatch):
  active = tmp_path / "active"
  cache = tmp_path / "cache"
  monkeypatch.setenv("PARAMS_ROOT", str(tmp_path / "ambient-params"))
  check = active / "tools/ody/checks/model_e2e.py"
  check.parent.mkdir(parents=True)
  check.write_text("import os\n" + f"assert os.environ['PARAMS_ROOT'] == {str(cache / 'params')!r}\n"
                   + "\n".join(f"print({line!r})" for line in SMOKE) + "\n", encoding="utf-8")
  manifest = json.dumps({"build": ATTEMPT.build, "revision": ATTEMPT.revision}).encode()
  (active / bench_lifecycle.RUNTIME_MANIFEST).write_bytes(manifest)
  with (tmp_path / "runtime.lock").open("wb") as lease:
    outputs = bench_lifecycle.run_models(active, ATTEMPT, lease.fileno(), hashlib.sha256(manifest).hexdigest(), cache, timeout=5)
  assert outputs == SMOKE


@pytest.mark.parametrize("field,value", [("token", "c" * 32), ("manifest_sha256", "d" * 64)], ids=["old-token", "wrong-manifest"])
def test_receipt_must_match_attempt_and_artifact_manifest(field, value):
  payload = receipt_bytes(**{field: value})

  with pytest.raises(bench_lifecycle.BenchError, match="does not match the active trial and manifest"):
    bench_lifecycle.verify_receipt(payload, ATTEMPT, MANIFEST_DIGEST)


@pytest.mark.parametrize("results,reason", [
  (None, "invalid model smoke output"),
  ([SMOKE[0], 21], "invalid model smoke output"),
  ([SMOKE[0]], "missing successful driving model"),
  (["driver monitoring: 553 values finite=False", SMOKE[1]], "missing successful driver monitoring"),
], ids=["not-a-list", "not-all-strings", "missing-driving", "nonfinite-monitoring"])
def test_receipt_requires_finite_monitoring_and_driving_outputs(results, reason):
  with pytest.raises(bench_lifecycle.BenchError, match=reason):
    bench_lifecycle.verify_receipt(receipt_bytes(model_smoke=results), ATTEMPT, MANIFEST_DIGEST)
