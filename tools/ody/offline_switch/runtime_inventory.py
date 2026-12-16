"""Audit RP-75 runtime artifacts without loading a model, executable, or device."""

import argparse
import hashlib
import json
import os
import re
import struct
import subprocess
from pathlib import Path

from run_source_bench import PLATFORM_FILES, REVISIONS
from source_inventory import InventoryError, verify_checkout


ARCHITECTURES = {"x86_64": 62, "aarch64": 183}
MODEL_DIR = "openpilot/selfdrive/modeld/models"
MODEL_FILES = (
  "driving_tinygrad.pkl", "dmonitoring_model_tinygrad.pkl",
  "driving_warp_1344x760_tinygrad.pkl", "driving_warp_1928x1208_tinygrad.pkl",
  "dm_warp_1344x760_tinygrad.pkl", "dm_warp_1928x1208_tinygrad.pkl",
)
NATIVE_FILES = (
  "openpilot/common/libparams_c.so", "msgq_repo/msgq/ipc_pyx.so", "msgq_repo/msgq/visionipc/visionipc_pyx.so",
  "openpilot/system/loggerd/loggerd", "openpilot/system/loggerd/encoderd", "openpilot/system/loggerd/bootlog",
  "openpilot/sunnypilot/selfdrive/locationd/locationd",
  "openpilot/selfdrive/locationd/models/generated/libpose.so", "openpilot/selfdrive/locationd/models/generated/libcar.so",
  "openpilot/sunnypilot/selfdrive/locationd/models/generated/liblive.so", "rednose_repo/rednose/helpers/ekf_sym_pyx.so",
  *("openpilot/selfdrive/controls/lib/longitudinal_mpc_lib/c_generated_code/" + library for library in (
    "acados_ocp_solver_pyx.so", "libacados_ocp_solver_long.so", "libacados.so", "libhpipm.so", "libblasfeo.so", "libqpOASES_e.so.3.1",
  )),
)
AGNOS_NATIVE_FILES = ("openpilot/system/camerad/camerad",)
REQUIRED_LAUNCH_FILES = ("launch_openpilot.sh", "launch_chffrplus.sh", "launch_env.sh")


def _read_artifact(root: Path, name: str) -> tuple[Path, dict]:
  file = root / name
  if file.resolve() != file or not file.is_file():
    raise InventoryError(f"missing regular artifact: {name}")
  with file.open("rb") as stream:
    start = stream.read(64)
    if not start or start.startswith(b"version https://git-lfs.github.com/spec/v1\n"):
      raise InventoryError(f"empty artifact or LFS pointer: {name}")
    stream.seek(0)
    digest = hashlib.file_digest(stream, "sha256").hexdigest()
  return file, {"bytes": file.stat().st_size, "sha256": digest}


def _native_metadata(file: Path, architecture: str) -> dict:
  with file.open("rb") as stream:
    ident = stream.read(64)
  if len(ident) != 64 or ident[:7] != b"\x7fELF\x02\x01\x01":
    raise InventoryError(f"expected little-endian ELF64: {file}")
  elf_type, machine = struct.unpack_from("<HH", ident, 16)
  if machine != ARCHITECTURES[architecture] or elf_type not in (2, 3):
    raise InventoryError(f"expected {architecture} executable or shared library, found ELF type {elf_type}, machine {machine}: {file}")
  offset = struct.unpack_from("<Q", ident, 32)[0]
  header_size, entry_size, entries = struct.unpack_from("<HHH", ident, 52)
  if header_size != 64 or entry_size != 56 or not entries or offset < header_size or offset + entry_size * entries > file.stat().st_size:
    raise InventoryError(f"invalid ELF program header table: {file}")

  # readelf inspects metadata without executing the artifact or its dynamic loader.
  result = subprocess.run(["readelf", "--wide", "--program-headers", "--dynamic", "--version-info", str(file)], capture_output=True, text=True,
                          env=dict(os.environ, LC_ALL="C"), check=False)
  if result.returncode or not re.search(r"^\s+LOAD\s", result.stdout, re.M):
    raise InventoryError(f"readelf rejected {file}: {result.stderr.strip()}")
  interp = re.search(r"Requesting program interpreter: ([^\]]+)", result.stdout)
  interpreter = interp.group(1) if interp else None
  if architecture == "aarch64" and interpreter and interpreter != "/lib/ld-linux-aarch64.so.1":
    raise InventoryError(f"unexpected AArch64 interpreter {interpreter}: {file}")
  version_needs = {}
  version_section = result.stdout.partition("Version needs section")[2]
  library = None
  for line in version_section.splitlines():
    if match := re.search(r"File: (\S+)\s+Cnt:", line):
      library = match.group(1)
      version_needs[library] = []
    if library and (match := re.search(r"Name: (\S+)\s+Flags:", line)):
      version_needs[library].append(match.group(1))
  return {
    "machine": architecture,
    "interpreter": interpreter,
    "needed": re.findall(r"\(NEEDED\)[^\[]*\[([^\]]+)\]", result.stdout),
    "search_paths": [part for value in re.findall(r"\((?:RUNPATH|RPATH)\)[^\[]*\[([^\]]+)\]", result.stdout) for part in value.split(":")],
    "version_needs": version_needs,
  }


def inventory(checkout: Path, build: str, architecture: str) -> dict:
  root = checkout.resolve()
  source = verify_checkout(root, REVISIONS[build])
  native = NATIVE_FILES + (AGNOS_NATIVE_FILES if architecture == "aarch64" else ())
  files = {}
  for name in (*native, *REQUIRED_LAUNCH_FILES, *PLATFORM_FILES.values(), *(f"{MODEL_DIR}/{model}" for model in MODEL_FILES)):
    file, metadata = _read_artifact(root, name)
    if name in native:
      metadata.update(_native_metadata(file, architecture))
    files[name] = metadata
  return {"build": build, "architecture": architecture, "source": source, "artifacts": files,
          "scope": "static artifact identity and ELF metadata"}


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("checkout", type=Path)
  parser.add_argument("build", choices=REVISIONS)
  parser.add_argument("--architecture", choices=ARCHITECTURES, required=True)
  args = parser.parse_args()
  try:
    report = inventory(args.checkout, args.build, args.architecture)
  except (InventoryError, OSError) as exc:
    parser.exit(1, f"Runtime inventory failed: {exc}\n")
  print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
  main()
