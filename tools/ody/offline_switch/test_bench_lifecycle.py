import hashlib
import json
import os
import platform
import sys
import time

import pytest

from tools.ody.offline_switch import bench_lifecycle
from tools.ody.offline_switch.app_exchange import DirectoryHandoff, HandoffStatus
from tools.ody.offline_switch.bench import AGNOS_MANIFEST, PANDA_APP, PANDA_BOOTSTUB, Bundle


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="requires Linux pipe descriptors")

ATTEMPT = bench_lifecycle.BootAttempt("ody-test", "2" * 40, "a" * 32)
MANIFEST_DIGEST = "b" * 64
SETTINGS_IDENTITY = (1, 42)
SMOKE = ["driver monitoring: 553 values finite=True", "driving model: 21 outputs finite=True"]
SMOKE_PATH = "tools/ody/checks/model_e2e.py"


def receipt_bytes(**fields):
  receipt = {"build": ATTEMPT.build, "revision": ATTEMPT.revision, "token": ATTEMPT.token,
             "manifest_sha256": MANIFEST_DIGEST, "model_smoke": SMOKE, "settings_directory": SETTINGS_IDENTITY}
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
  assert bench_lifecycle.verify_receipt(received, ATTEMPT, MANIFEST_DIGEST, SETTINGS_IDENTITY) == SMOKE


def test_pipe_receipt_beyond_size_limit_is_rejected(monkeypatch):
  payload = receipt_bytes()
  monkeypatch.setattr(bench_lifecycle, "MAX_RECEIPT_BYTES", len(payload) - 1)

  with pytest.raises(bench_lifecycle.BenchError, match="exceeds its size limit"):
    read_from_closed_pipe(payload)


@pytest.mark.parametrize("payload", [b"", b'{"build": "ody-test",', b"not JSON"], ids=["early-eof", "partial-json", "invalid-json"])
def test_eof_without_a_valid_receipt_is_rejected(payload):
  received = read_from_closed_pipe(payload)

  with pytest.raises(bench_lifecycle.BenchError, match="missing or malformed"):
    bench_lifecycle.verify_receipt(received, ATTEMPT, MANIFEST_DIGEST, SETTINGS_IDENTITY)


def test_open_but_silent_pipe_writer_times_out():
  reader, writer = os.pipe()
  with os.fdopen(reader, "rb", buffering=0), os.fdopen(writer, "wb", buffering=0):
    with pytest.raises(bench_lifecycle.BenchError, match="timed out"):
      bench_lifecycle._read_receipt(reader, time.monotonic() + 0.05)


def test_duplicate_receipt_fields_do_not_override_identity():
  payload = b'{"build": "ody-dev",' + receipt_bytes()[1:]
  with pytest.raises(bench_lifecycle.BenchError, match="duplicate model readiness receipt fields"):
    bench_lifecycle.verify_receipt(payload, ATTEMPT, MANIFEST_DIGEST, SETTINGS_IDENTITY)


@pytest.mark.skipif(platform.machine() != "x86_64", reason="requires the Linux x86 smoke runner")
def test_leased_child_reports_identity_from_the_active_directory(tmp_path, monkeypatch):
  active = tmp_path / "handoff" / "active"
  cache = tmp_path / "cache"
  monkeypatch.setenv("PARAMS_ROOT", str(tmp_path / "ambient-params"))
  monkeypatch.setenv("OPENPILOT_PREFIX", "ambient-prefix")
  store = bench_lifecycle.SettingsStore.for_build(active, ATTEMPT.build)
  store.visible.mkdir(parents=True)
  check = active / SMOKE_PATH
  check.parent.mkdir(parents=True)
  check.write_text("import os\n" + f"assert os.environ['PARAMS_ROOT'] == {str(store.root)!r}\n"
                   + f"assert os.environ['OPENPILOT_PREFIX'] == {store.prefix!r}\n"
                   + "\n".join(f"print({line!r})" for line in SMOKE) + "\n", encoding="utf-8")
  manifest = json.dumps({"build": ATTEMPT.build, "revision": ATTEMPT.revision}).encode()
  (active / bench_lifecycle.RUNTIME_MANIFEST).write_bytes(manifest)
  with (tmp_path / "runtime.lock").open("wb") as lease:
    outputs = bench_lifecycle.run_models(active, ATTEMPT, lease.fileno(), hashlib.sha256(manifest).hexdigest(), cache,
                                         settings_identity=store.identity(), timeout=5)
  assert outputs == SMOKE


@pytest.mark.parametrize("reported", [(1, 43), (True, 42)], ids=["other-directory", "boolean-is-not-a-device-number"])
def test_receipt_rejects_wrong_settings_directory(reported):
  with pytest.raises(bench_lifecycle.BenchError, match="does not match the selected settings directory"):
    bench_lifecycle.verify_receipt(receipt_bytes(settings_directory=reported), ATTEMPT, MANIFEST_DIGEST, SETTINGS_IDENTITY)


@pytest.mark.skipif(platform.machine() != "x86_64", reason="requires the Linux x86 smoke runner")
def test_real_child_pairs_each_handoff_with_its_store_and_recovers_after_retarget(tmp_path, monkeypatch):
  names = ("ody-dev", "ody-test", "ody-next")
  session = tmp_path / "session"
  session.mkdir()
  smoke_script = """\
import json
import os
from pathlib import Path
root = Path(os.environ["PARAMS_ROOT"])
visible = root / os.environ["OPENPILOT_PREFIX"]
identity = json.loads(Path("rp75-runtime.json").read_bytes())
assert (visible / "preference").read_text() == identity["build"]
if os.getenv("RP75_TEST_RETARGET_SETTINGS") == identity["build"]:
  alternate = root / "alternate"
  alternate.mkdir()
  (alternate / "preference").write_text(identity["build"])
  visible.unlink()
  visible.symlink_to(alternate, target_is_directory=True)
""" + "\n".join(f"print({line!r})" for line in SMOKE) + "\n"
  bundles = {}
  for index, build in enumerate(names, 1):
    root = tmp_path / build
    revision = str(index) * 40
    files = {AGNOS_MANIFEST: b"AGNOS", PANDA_APP: b"Panda", PANDA_BOOTSTUB: b"stub", SMOKE_PATH: smoke_script.encode(),
             bench_lifecycle.RUNTIME_MANIFEST: json.dumps({"build": build, "revision": revision}).encode()}
    for relative, data in files.items():
      path = root / relative
      path.parent.mkdir(parents=True, exist_ok=True)
      path.write_bytes(data)
    bundles[build] = Bundle(root, revision, {relative: hashlib.sha256(data).hexdigest() for relative, data in files.items()})

  def parked():
    return HandoffStatus(True, True, time.monotonic())

  handoff = DirectoryHandoff.create(session, names[0], bundles, parked)
  identities = {}
  for build in names:
    store = bench_lifecycle.SettingsStore.for_build(handoff.active, build)
    backing = store.root / "values"
    backing.mkdir(parents=True)
    (backing / "preference").write_text(build)
    store.visible.symlink_to(backing, target_is_directory=True)
    identities[build] = store.identity()

  def check(attempt, lease):
    build = attempt.build
    return bench_lifecycle.run_models(handoff.active, attempt, lease, bundles[build].files[bench_lifecycle.RUNTIME_MANIFEST],
                                      session / "cache" / build, settings_identity=identities[build], timeout=5)

  # Traverse both directions for every pair, including switches between the candidates.
  for choice in (names[1], names[2], names[0], names[2], names[1], names[0]):
    attempt, outputs = handoff.check_boot(check, build=choice)
    assert (attempt.build, outputs) == (choice, SMOKE)

  for candidate in names[1:]:
    monkeypatch.setenv("RP75_TEST_RETARGET_SETTINGS", candidate)
    with pytest.raises(bench_lifecycle.BenchError, match="settings directory changed during model smoke"):
      handoff.check_boot(check, build=candidate)
    pending = handoff.selector._read()
    assert pending.build == candidate and pending.attempt is not None

    handoff = DirectoryHandoff(handoff.root, names[0], bundles, parked)
    recovered, outputs = handoff.check_boot(check)
    assert (recovered.build, outputs) == (names[0], SMOKE)
    assert handoff.selector._read().attempt is None


@pytest.mark.parametrize("field,value", [("token", "c" * 32), ("manifest_sha256", "d" * 64)], ids=["old-token", "wrong-manifest"])
def test_receipt_must_match_attempt_and_artifact_manifest(field, value):
  payload = receipt_bytes(**{field: value})

  with pytest.raises(bench_lifecycle.BenchError, match="does not match the active trial and manifest"):
    bench_lifecycle.verify_receipt(payload, ATTEMPT, MANIFEST_DIGEST, SETTINGS_IDENTITY)


@pytest.mark.parametrize("results,reason", [
  (None, "invalid model smoke output"),
  ([SMOKE[0], 21], "invalid model smoke output"),
  ([SMOKE[0]], "missing successful driving model"),
  (["driver monitoring: 553 values finite=False", SMOKE[1]], "missing successful driver monitoring"),
], ids=["not-a-list", "not-all-strings", "missing-driving", "nonfinite-monitoring"])
def test_receipt_requires_finite_monitoring_and_driving_outputs(results, reason):
  with pytest.raises(bench_lifecycle.BenchError, match=reason):
    bench_lifecycle.verify_receipt(receipt_bytes(model_smoke=results), ATTEMPT, MANIFEST_DIGEST, SETTINGS_IDENTITY)
