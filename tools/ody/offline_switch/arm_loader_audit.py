"""Audit declared AArch64 ELF dependencies and version nodes against an extracted filesystem."""

import argparse
import hashlib
import json
import re
import stat
import subprocess
from collections import deque
from pathlib import Path, PurePosixPath

from run_source_bench import REVISIONS
from runtime_inventory import AGNOS_NATIVE_FILES, NATIVE_FILES, _native_metadata, _read_artifact
from source_inventory import InventoryError


INTERPRETER = "/lib/ld-linux-aarch64.so.1"
LIBRARY_NAME = re.compile(r"[A-Za-z0-9_+.-]+")
ENV = {"LC_ALL": "C", "PATH": "/usr/bin:/bin"}


def _load_record(path: Path) -> tuple[dict, str]:
  data = path.read_bytes()
  return json.loads(data), hashlib.sha256(data).hexdigest()


def _bench_inputs(folder: Path) -> tuple[dict, dict]:
  ipc_name, params_name = "arm-python-ipc-qa.json", "arm-params-qa.json"
  ipc, ipc_hash = _load_record(folder / ipc_name)
  params, params_hash = _load_record(folder / params_name)
  measurements = {}
  for build, revision in REVISIONS.items():
    msgq = ipc["builds"][build]
    settings = params["builds"][build]
    if (msgq["revision"], settings["revision"]) != (revision, revision):
      raise InventoryError(f"the ARM records differ from the exact source pin for {build}")
    extensions = msgq["python"]["extensions"]
    for name in ("msgq/ipc_pyx.so", "msgq/visionipc/visionipc_pyx.so"):
      measurements[f"{build}/{name}"] = extensions[name]
    measurements[f"{build}/msgq-tests-aarch64"] = msgq["artifact"]
    measurements[f"{build}/libparams_c.so"] = settings["artifact"]
  return measurements, {ipc_name: ipc_hash, params_name: params_hash}


def _runtime_inputs(path: Path) -> tuple[dict, dict]:
  report, digest = _load_record(path)
  build = report["build"]
  if build not in REVISIONS or report["architecture"] != "aarch64" or report["source"]["revision"] != REVISIONS[build]:
    raise InventoryError("expected an exact AArch64 runtime inventory from one of the three published pins")
  return {f"{build}/{name}": report["artifacts"][name] for name in (*NATIVE_FILES, *AGNOS_NATIVE_FILES)}, {"runtime_inventory": digest}


def _canonical(root: Path, name: str) -> Path:
  """Resolve absolute image paths and links in the supplied image, never in the host root."""
  target = PurePosixPath(name)
  if target.anchor != "/":
    raise InventoryError(f"an absolute image path is required: {name}")
  pending = deque(target.parts[1:])
  parts = []
  links = 0
  while pending:
    part = pending.popleft()
    if part == "..":
      if not parts:
        raise InventoryError(f"an image path would escape its root: {name}")
      parts.pop()
      continue
    current = root.joinpath(*parts, part)
    if not stat.S_ISLNK(current.lstat().st_mode):
      parts.append(part)
      continue
    links += 1
    if links > 40:
      raise InventoryError(f"too many symlink traversals in the image for {name}")
    link = PurePosixPath(current.readlink().as_posix())
    if link.is_absolute():
      parts.clear()
    pending.extendleft(reversed(link.parts[1:] if link.is_absolute() else link.parts))
  return root.joinpath(*parts)


def _provider_metadata(path: Path) -> dict:
  metadata = _native_metadata(path, "aarch64")
  result = subprocess.run(["readelf", "--wide", "--dynamic", "--version-info", str(path)], env=ENV, capture_output=True,
                          text=True, check=False, timeout=30)
  if result.returncode:
    raise InventoryError(f"readelf could not inspect provider {path.name}")
  sonames = re.findall(r"\(SONAME\)[^\[]*\[([^\]]+)\]", result.stdout)
  if len(sonames) != 1:
    raise InventoryError(f"expected one provider SONAME in {path.name}")
  definitions = result.stdout.partition("Version definition section")[2].partition("Version needs section")[0]
  metadata["version_definitions"] = sorted(set(re.findall(r"\bIndex: \d+\s+Cnt: \d+\s+Name: (\S+)", definitions)))
  metadata["soname"] = sonames[0]
  return metadata


def _validate_requirements(name: str, record: dict) -> None:
  if record["machine"] != "aarch64":
    raise InventoryError(f"unexpected artifact architecture for {name}")
  if record["search_paths"]:
    raise InventoryError(f"embedded library search paths need a target-runner check for {name}")
  if record["interpreter"] not in (None, INTERPRETER):
    raise InventoryError(f"unexpected interpreter for {name}")
  if set(record["version_needs"]) - set(record["needed"]):
    raise InventoryError(f"version requirements name undeclared libraries for {name}")


def audit(root: Path, library_dirs: list[str], artifacts: dict) -> dict:
  root = root.resolve(strict=True)
  if root == Path("/") or not root.is_dir() or Path("/AGNOS").exists():
    raise InventoryError("use a separate extracted target filesystem on an off-device host")
  if not artifacts or not library_dirs:
    raise InventoryError("expected a declared library set and artifact requirements")
  if any(PurePosixPath(directory).anchor != "/" for directory in library_dirs):
    raise InventoryError("library directories must be absolute paths inside the extracted filesystem")
  providers = {}

  def locate(name: str) -> Path:
    if not LIBRARY_NAME.fullmatch(name) or name in (".", ".."):
      raise InventoryError(f"unsupported dependency name: {name}")
    matches = set()
    for directory in library_dirs:
      try:
        matches.add(_canonical(root, f"{directory.rstrip('/')}/{name}"))
      except FileNotFoundError:
        continue
    if not matches:
      raise InventoryError(f"missing provider in declared library directories: {name}")
    if len(matches) != 1:
      raise InventoryError(f"multiple distinct providers in declared library directories: {name}")
    return next(iter(matches))

  def resolve(name: str) -> dict:
    if name not in providers:
      path = locate(name)
      if not path.is_file():
        raise InventoryError(f"provider is not a regular file: {name}")
      _, digest = _read_artifact(root, path.relative_to(root).as_posix())
      metadata = _provider_metadata(path)
      if metadata["soname"] != name:
        raise InventoryError(f"provider SONAME differs from the required name: {name}")
      providers[name] = {"path": "/" + path.relative_to(root).as_posix(), **digest, **metadata}
      verify(name, metadata)
    return providers[name]

  def verify(name: str, requirements: dict) -> None:
    _validate_requirements(name, requirements)
    for required in requirements["needed"]:
      provider = resolve(required)
      missing = set(requirements["version_needs"].get(required, ())) - set(provider["version_definitions"])
      if missing:
        raise InventoryError(f"{name} needs version nodes missing from {required}: {', '.join(sorted(missing))}")

  loader = _canonical(root, INTERPRETER)
  _validate_requirements(INTERPRETER, _native_metadata(loader, "aarch64"))
  if locate(Path(INTERPRETER).name) != loader:
    raise InventoryError("the declared library set resolves the loader name to a different interpreter")
  resolve(Path(INTERPRETER).name)
  for name, requirements in artifacts.items():
    verify(name, requirements)
  return {"interpreter": INTERPRETER, "library_directories": library_dirs,
          "artifacts": {name: {key: metadata[key] for key in ("sha256", "interpreter", "needed", "version_needs")}
                        for name, metadata in artifacts.items()},
          "providers": {name: {key: metadata[key] for key in ("path", "sha256", "needed", "version_needs")}
                        for name, metadata in providers.items()}}


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("image", type=Path, help="root of the extracted filesystem")
  parser.add_argument("--library-dir", action="append", required=True, help="absolute path inside the image, repeated per declared directory")
  source = parser.add_mutually_exclusive_group(required=True)
  source.add_argument("--bench-records", action="store_true", help="use the published native ARM CPU, IPC and Params requirement records")
  source.add_argument("--runtime-inventory", type=Path, help="AArch64 report from runtime_inventory.py")
  args = parser.parse_args()
  try:
    artifacts, receipts = (_bench_inputs(Path(__file__).resolve().parent) if args.bench_records
                           else _runtime_inputs(args.runtime_inventory))
    result = audit(args.image, args.library_dir, artifacts)
  except (InventoryError, KeyError, ValueError, OSError, subprocess.SubprocessError) as exc:
    parser.exit(1, f"ARM declared dependency audit failed: {exc}\n")
  print(json.dumps({"scope": "static AArch64 ELF dependency names and version nodes from declared image directories",
                    "input_sha256": receipts, **result}, indent=2, sort_keys=True))


if __name__ == "__main__":
  main()
