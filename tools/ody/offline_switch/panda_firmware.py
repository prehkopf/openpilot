"""Verify the pinned Panda H7 app signature and paired bench bootstub offline."""

import base64
import hashlib
import struct
from dataclasses import dataclass
from pathlib import Path

from bench import BenchError
from source_inventory import _git


PANDA_REVISION = "9b969b15bf3e822567eb266cfae679353e167088"
SIGNATURE_SIZE = 128
MIN_VERSION = 2
MAX_SIGNED_LENGTH = 0x1000000 - 0x4000 - 4 - SIGNATURE_SIZE
MAX_PLATFORM_SAMPLE_AGE = 2.0  # The isolated admission fixture supplies its own clock and boot scope.


@dataclass(frozen=True)
class InstalledPlatform:
  observed_at: float
  boot_scope: str
  agnos_version: str
  internal_h7: bool
  mode: str
  app_signature: bytes | None
  bootstub_sha256: str | None


def verify_installed_platform(sample: InstalledPlatform | None, *, now: float, boot_scope: str,
                              expected_signature_sha256: str, expected_bootstub_sha256: str) -> None:
  """Check evidence from the owning observer, using the already verified bundle fingerprints."""
  if sample is None or sample.boot_scope != boot_scope or not 0 <= now - sample.observed_at <= MAX_PLATFORM_SAMPLE_AGE:
    raise BenchError("fresh platform evidence from this boot is required")
  if sample.agnos_version != "19.9":
    raise BenchError("the observed AGNOS version differs from the selected bundle")
  if sample.internal_h7 is not True or sample.mode != "application":
    raise BenchError("the observed internal H7 is outside application mode")
  if not isinstance(sample.app_signature, bytes) or len(sample.app_signature) != SIGNATURE_SIZE:
    raise BenchError("the full installed Panda signature is required")
  if hashlib.sha256(sample.app_signature).hexdigest() != expected_signature_sha256:
    raise BenchError("the installed Panda application signature differs")
  if sample.bootstub_sha256 != expected_bootstub_sha256:
    raise BenchError("the installed Panda bootstub identity is missing or differs")


def _signed_parts(app: bytes) -> tuple[bytes, bytes, int]:
  if not 16 + SIGNATURE_SIZE <= len(app) <= MAX_SIGNED_LENGTH + SIGNATURE_SIZE:
    raise BenchError("Panda H7 application has an invalid signed size")
  length, = struct.unpack_from("<I", app)
  if length != len(app) - SIGNATURE_SIZE:
    raise BenchError("Panda H7 signed length does not match the file boundary")
  tag, version = struct.unpack_from("<4sI", app, length - 8)
  if tag != b"VERS" or version < MIN_VERSION:
    raise BenchError("Panda H7 signed version footer is invalid")
  return app[4:length], app[length:], version


def _public_key(data: bytes) -> tuple[int, int]:
  fields = data.split(maxsplit=2)
  if len(fields) < 2 or fields[0] != b"ssh-rsa":
    raise BenchError("pinned Panda trust key is not an OpenSSH RSA key")
  try:
    payload = base64.b64decode(fields[1], validate=True)
  except ValueError:
    raise BenchError("pinned Panda trust key encoding is invalid") from None
  parts = []
  for _ in range(3):
    if len(payload) < 4:
      raise BenchError("pinned Panda trust key is truncated")
    size, = struct.unpack_from(">I", payload)
    if not 0 < size <= len(payload) - 4:
      raise BenchError("pinned Panda trust key is truncated")
    parts.append(payload[4:4 + size])
    payload = payload[4 + size:]

  algorithm, encoded_exponent, encoded_modulus = parts
  exponent = int.from_bytes(encoded_exponent, "big", signed=True)
  modulus = int.from_bytes(encoded_modulus, "big", signed=True)
  if payload or algorithm != b"ssh-rsa" or exponent not in (3, 65537) or modulus.bit_length() != 1024 or modulus <= 0 or modulus % 2 != 1:
    raise BenchError("pinned Panda trust key format is unsupported")
  return modulus, exponent


def _bootstub_key_record(modulus: int, exponent: int) -> bytes:
  # The pinned bootstub stores its public RSA key as a little-endian RSAPublicKey.
  inverse = -pow(modulus, -1, 2 ** 32) % (2 ** 32)
  montgomery = pow(2, 2 * SIGNATURE_SIZE * 8, modulus)
  return (struct.pack("<II", SIGNATURE_SIZE // 4, inverse) + modulus.to_bytes(SIGNATURE_SIZE, "little")
          + montgomery.to_bytes(SIGNATURE_SIZE, "little") + struct.pack("<I", exponent))


def verify_h7(panda: Path, app: bytes, bootstub: bytes) -> dict:
  """Check the pinned bootstub's signed-app format using public keys only."""
  revision = _git(panda, "rev-parse", "HEAD").decode().strip()
  if revision != PANDA_REVISION:
    raise BenchError("Panda H7 format verification requires the pinned Panda revision")
  payload, signature, footer_version = _signed_parts(app)
  digest = hashlib.sha1(payload).digest()  # The pinned H7 firmware format specifies SHA-1.
  encoded = b"\x00\x01" + b"\xff" * (SIGNATURE_SIZE - len(digest) - 3) + b"\x00" + digest
  signature_value = int.from_bytes(signature, "big")
  signers = []
  bootstub_keys = []
  for name in ("release", "debug"):
    modulus, exponent = _public_key(_git(panda, "show", f"{revision}:board/crypto/certs/{name}.pub"))
    if signature_value < modulus and pow(signature_value, exponent, modulus).to_bytes(SIGNATURE_SIZE, "big") == encoded:
      signers.append(name)
    if _bootstub_key_record(modulus, exponent) in bootstub:
      bootstub_keys.append(name)
  if len(signers) != 1:
    raise BenchError("Panda H7 app does not verify under exactly one pinned trust key")
  signer, = signers
  if signer not in bootstub_keys or "release" not in bootstub_keys:
    raise BenchError("Panda H7 bootstub is missing the required pinned public trust record")
  return {"panda_revision": revision, "app_signature_verified_as": signer, "signed_footer_version": footer_version,
          "app_sha256": hashlib.sha256(app).hexdigest(), "app_signature_sha256": hashlib.sha256(signature).hexdigest(),
          "bootstub_sha256": hashlib.sha256(bootstub).hexdigest(), "bootstub_embedded_trust_records": bootstub_keys}
