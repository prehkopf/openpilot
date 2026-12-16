"""Share verified files in the sealed PC build set and test its transport."""

import argparse
import hashlib
import json
import os
import stat
import subprocess
import tarfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from bench import BenchError, Bundle
from bench_lifecycle import RUNTIME_MANIFEST
from run_source_bench import REVISIONS
from source_inventory import _git, verify_checkout
from updater_bench import ORIGIN, _require_bench


def _allocated_bytes(roots: Iterable[Path]) -> int:
  blocks = {}
  for root in roots:
    for path in (root, *root.rglob("*")):
      info = path.lstat()
      blocks[(info.st_dev, info.st_ino)] = info.st_blocks
  return sum(blocks.values()) * 512


def _shareable(relative: str) -> bool:
  parts = Path(relative).parts
  if ".git" not in parts:
    return True
  index = parts.index(".git")
  return parts[index + 1:index + 3] == ("lfs", "objects")


def share_sealed_files(root: Path, bundles: Iterable[Bundle]) -> dict:
  bundles = tuple(bundles)
  if not bundles or any(bundle.root.parent != root for bundle in bundles):
    raise BenchError("shared files must belong to the same private sealed directory")
  for bundle in bundles:
    bundle.verify()

  before = _allocated_bytes(bundle.root for bundle in bundles)
  originals = {}
  linked_files = 0
  with TemporaryDirectory(prefix="rp75-sealed-link-", dir=root.parent) as scratch:
    pending = Path(scratch) / "link"
    for bundle in bundles:
      for relative, digest in bundle.files.items():
        path = bundle.root / relative
        info = path.lstat()
        if info.st_nlink != 1:
          raise BenchError(f"sealed input already has inode aliases: {relative}")
        if not info.st_blocks or not _shareable(relative):
          continue
        key = (digest, stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid)
        original = originals.setdefault(key, path)
        if path != original:
          os.link(original, pending, follow_symlinks=False)
          os.replace(pending, path)
          linked_files += 1
  after = _allocated_bytes(bundle.root for bundle in bundles)
  return {"allocated_bytes_before": before, "allocated_bytes_after": after, "saved_bytes": before - after,
          "deduplicated_regular_files": linked_files}


@contextmanager
def read_only_sealed(root: Path) -> Iterator[None]:
  """The caller owns a private mount namespace and the disposable sealed directory."""
  _require_bench()
  if (root.resolve() != root or not root.is_dir() or root.name != "sealed"
      or not root.parent.name.startswith("rp75-real-app-") or root.parent.stat().st_mode & 0o077):
    raise BenchError("expected a private sealed bench directory")
  subprocess.run(["mount", "--bind", str(root), str(root)], check=True, timeout=15)
  try:
    subprocess.run(["mount", "-o", "remount,bind,ro", str(root)], check=True, timeout=15)
    if not os.statvfs(root).f_flag & os.ST_RDONLY:
      raise BenchError("sealed package aliases are writable")
    yield
  finally:
    subprocess.run(["umount", str(root)], check=True, timeout=15)


def verify_private_copy(root: Path, bundle: Bundle) -> None:
  for relative in bundle.files:
    if (root / relative).lstat().st_nlink != 1:
      raise BenchError(f"app copy shares a file inode: {relative}")


def _package_bundles(root: Path) -> tuple[Bundle, ...]:
  if {path.name for path in root.iterdir()} != REVISIONS.keys():
    raise BenchError("sealed directory must contain the three exact package roots")
  bundles = []
  for build, revision in REVISIONS.items():
    directory = root / build
    manifest_path = directory / RUNTIME_MANIFEST
    if directory.is_symlink() or manifest_path.is_symlink() or not manifest_path.is_file():
      raise BenchError(f"missing regular portable manifest: {build}")
    raw = manifest_path.read_bytes()
    manifest = json.loads(raw)
    if (manifest["build"], manifest["revision"]) != (build, revision):
      raise BenchError(f"wrong portable package identity: {build}")
    hashes = manifest["artifacts"] | {RUNTIME_MANIFEST: hashlib.sha256(raw).hexdigest()}
    bundle = Bundle(directory, revision, hashes, manifest["symlinks"])
    bundle.verify()
    bundles.append(bundle)
  return tuple(bundles)


def _alias_groups(bundles: Iterable[Bundle]) -> list:
  groups = {}
  link_counts = {}
  for bundle in bundles:
    for relative in bundle.files:
      info = (bundle.root / relative).lstat()
      inode = (info.st_dev, info.st_ino)
      link_counts[inode] = info.st_nlink
      groups.setdefault(inode, []).append((bundle.root.name, relative, stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid))
  if any(len(group) != link_counts[inode] for inode, group in groups.items()):
    raise BenchError("a sealed file has an alias outside the package set")
  return sorted(sorted(group) for group in groups.values())


def verify_archive_transport(root: Path) -> dict:
  with read_only_sealed(root), TemporaryDirectory(prefix="rp75-sealed-transport-") as directory:
    bundles = _package_bundles(root)
    aliases = _alias_groups(bundles)
    shared_groups = sum(len(group) > 1 for group in aliases)
    if not shared_groups:
      raise BenchError("archive audit requires a shared sealed set")
    scratch = Path(directory)
    archive_path, restored = scratch / "sealed.tar.gz", scratch / "restored"
    with tarfile.open(archive_path, "x:gz", compresslevel=1, dereference=False) as archive:
      archive.add(root, arcname="sealed")
    restored.mkdir()
    # Only unpack the archive just produced from the verified read-only set.
    with tarfile.open(archive_path, "r:gz") as archive:
      archive.extractall(restored, filter="tar")
    restored_bundles = tuple(replace(bundle, root=restored / "sealed" / bundle.root.name) for bundle in bundles)
    checkouts = {}
    for bundle in restored_bundles:
      bundle.verify()
      identity = verify_checkout(bundle.root, bundle.revision)
      branch = _git(bundle.root, "branch", "--show-current").decode().strip()
      origin = _git(bundle.root, "remote", "get-url", "origin").decode().strip()
      status = _git(bundle.root, "submodule", "status", "--recursive").splitlines()
      if branch != bundle.root.name or origin != ORIGIN or not status or any(not line.startswith(b" ") for line in status):
        raise BenchError(f"unpacked checkout lost its Git identity: {bundle.root.name}")
      checkouts[branch] = {"revision": identity["revision"], "origin": origin, "lfs_files": identity["lfs_files"],
                           "initialized_submodules": len(status)}
    if _alias_groups(restored_bundles) != aliases:
      raise BenchError("unpacked package changed the file alias groups or permissions")
    with archive_path.open("rb") as stream:
      digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"scope": "transport of a verified PC sealed set through a scratch gzip tar archive",
            "archive_bytes": archive_path.stat().st_size, "archive_sha256": digest, "shared_inode_groups": shared_groups,
            "restored_allocated_bytes": _allocated_bytes(bundle.root for bundle in restored_bundles),
            "exact_file_digests_symlinks_modes_and_alias_groups": True, "restored_checkouts": checkouts}


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("sealed", type=Path, help="private, populated sealed set from an off-device PC bench")
  args = parser.parse_args()
  try:
    print(json.dumps(verify_archive_transport(args.sealed), indent=2, sort_keys=True))
  except (KeyError, OSError, ValueError, subprocess.SubprocessError, tarfile.TarError) as exc:
    parser.exit(1, f"RP-75 transport bench failed: {exc}\n")


if __name__ == "__main__":
  main()
