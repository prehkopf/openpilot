"""Verify hydrated source and pinned submodules without fetching."""

import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path, PurePosixPath


class InventoryError(ValueError):
  pass


def _git(root: Path, *args: str) -> bytes:
  result = subprocess.run(
    ["git", "-C", str(root), "-c", "core.fsmonitor=false", *args], capture_output=True, check=False,
    env=dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1"),
  )
  if result.returncode:
    raise InventoryError(f"{root}: git {args[0]} failed: {result.stderr.decode(errors='replace').strip()}")
  return result.stdout


def _checkout_path(root: Path, relative: str) -> Path:
  path = PurePosixPath(relative)
  if not path.parts or path.is_absolute() or ".." in path.parts or "\\" in relative:
    raise InventoryError(f"{root}: invalid checkout path: {relative}")
  target = root.joinpath(*path.parts)
  if target.resolve() != target or target.is_symlink():
    raise InventoryError(f"{root}: symlink in checkout path: {relative}")
  return target


def _verify_lfs(root: Path, revision: str) -> tuple[int, int]:
  entries = json.loads(_git(root, "lfs", "ls-files", "--json", revision))["files"] or []
  seen = set()
  total = 0
  for entry in entries:
    name, size, oid = entry["name"], entry["size"], entry["oid"]
    if name in seen or re.fullmatch(r"[0-9a-f]{64}", oid) is None or type(size) is not int or size < 0:
      raise InventoryError(f"{root}: invalid LFS inventory entry: {name}")
    path = _checkout_path(root, name)
    if not path.is_file():
      raise InventoryError(f"{root}: missing LFS payload: {name}")
    if path.stat().st_size != size:
      raise InventoryError(f"{root}: LFS size mismatch or unhydrated pointer: {name}")
    with path.open("rb") as stream:
      if hashlib.file_digest(stream, "sha256").hexdigest() != oid:
        raise InventoryError(f"{root}: LFS hash mismatch: {name}")
    seen.add(name)
    total += size
  return len(seen), total


def verify_checkout(root: Path, expected_revision: str) -> dict:
  """Inventory checked-out bytes. Git objects and source caches alone do not count."""
  root = root.resolve()
  if re.fullmatch(r"[0-9a-f]{40}", expected_revision) is None:
    raise InventoryError("a full expected Git commit is required")
  top_level = Path(os.fsdecode(_git(root, "rev-parse", "--show-toplevel").rstrip(b"\n"))).resolve()
  if top_level != root:
    raise InventoryError(f"{root}: checkout is missing or resolves to a parent repository")
  revision = _git(root, "rev-parse", "HEAD").decode().strip()
  if revision != expected_revision:
    raise InventoryError(f"{root}: expected {expected_revision}, found {revision}")
  lfs_files, lfs_bytes = _verify_lfs(root, revision)
  for entry in _git(root, "ls-files", "-v", "-z").split(b"\0"):
    if entry and (entry[:1].islower() or entry.startswith(b"S ")):
      raise InventoryError(f"{root}: index marks a tracked file as hidden from checks: {os.fsdecode(entry[2:])}")
  if _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=no", "--ignore-submodules=all"):
    raise InventoryError(f"{root}: tracked source differs from {revision}")

  submodules = {}
  for entry in _git(root, "ls-tree", "-r", "-z", revision).split(b"\0"):
    if not entry.startswith(b"160000 commit "):
      continue
    metadata, name = entry.split(b"\t", 1)
    child_revision = metadata.split()[2].decode()
    relative = os.fsdecode(name)
    submodules[relative] = verify_checkout(_checkout_path(root, relative), child_revision)
  return {"revision": revision, "lfs_files": lfs_files, "lfs_bytes": lfs_bytes, "submodules": submodules}


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("checkout", type=Path)
  parser.add_argument("revision", help="trusted full Git commit")
  args = parser.parse_args()
  try:
    report = verify_checkout(args.checkout, args.revision)
  except (InventoryError, OSError, KeyError, json.JSONDecodeError) as exc:
    parser.exit(1, f"Source inventory failed: {exc}\n")
  print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
  main()
