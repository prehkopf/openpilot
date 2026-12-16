"""Rehydrate each exact Git source and its submodules from portable local objects."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from app_exchange import _hold_lock
from bench import BenchError, BootAttempt
from bench_lifecycle import RUNTIME_MANIFEST, run_models
from run_source_bench import REVISIONS
from runtime_inventory import inventory
from settings_native import run_settings, scratch_store
from source_inventory import InventoryError, verify_checkout
from updater_bench import ENV, ORIGIN, _require_bench, _verify_updater


LFS_VERSION = b"version https://git-lfs.github.com/spec/v1"
GIT_ENV = dict(ENV, GIT_OPTIONAL_LOCKS="0")


def _require(condition: bool, message: str) -> None:
  if not condition:
    raise BenchError(message)


def _git(root: Path, *args: str, local_fetch: bool = False, input_data: bytes | None = None) -> bytes:
  env = dict(GIT_ENV, GIT_ALLOW_PROTOCOL="file") if local_fetch else GIT_ENV
  result = subprocess.run(["git", *args], cwd=root, env=env, input=input_data, capture_output=True, check=False, timeout=150)
  if result.returncode:
    raise BenchError(f"portable Git {args[0]} failed: {result.stderr.decode(errors='replace')[-2048:]}")
  return result.stdout


def _path(root: Path, relative: str) -> Path:
  name = PurePosixPath(relative)
  _require(not name.is_absolute() and bool(name.parts) and ".." not in name.parts and "\\" not in relative, "invalid snapshot path")
  target = root.joinpath(*name.parts)
  _require(target.resolve() == target, "snapshot path traverses a symlink")
  return target


def _module_origins(source: Path, revision: str) -> dict[str, str]:
  records = _git(source, "config", "-z", "--blob", f"{revision}:.gitmodules", "--get-regexp", r"^submodule\..*\.path$")
  result = {}
  for entry in records.split(b"\0")[:-1]:
    key, path = entry.decode().split("\n", 1)
    url = _git(source, "config", "--blob", f"{revision}:.gitmodules", "--get", key.removesuffix(".path") + ".url").decode().strip()
    _require(path not in result and bool(re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+", url)), "unexpected published submodule origin")
    result[path] = url
  return result


def _seed_git(source: Path, target: Path, revision: str, origin: str, branch: str | None) -> None:
  target.mkdir(parents=True)
  _git(target, "init", "--quiet", "--template=", "--initial-branch=rp75-import")
  _git(target, "fetch", "--quiet", "--depth=1", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
       source.as_uri(), revision, local_fetch=True)
  if branch is None:
    _git(target, "update-ref", "--no-deref", "HEAD", revision)
  else:
    _git(target, "update-ref", f"refs/heads/{branch}", revision)
    _git(target, "update-ref", f"refs/remotes/origin/{branch}", revision)
    _git(target, "symbolic-ref", "HEAD", f"refs/heads/{branch}")
    _git(target, "config", f"branch.{branch}.remote", "origin")
    _git(target, "config", f"branch.{branch}.merge", f"refs/heads/{branch}")
  _git(target, "remote", "add", "origin", origin)
  _git(target, "read-tree", revision)


def _lfs_cache(root: Path, oid: str) -> Path:
  _require(bool(re.fullmatch(r"[0-9a-f]{64}", oid)), "invalid LFS object digest")
  return _path(root, f".git/lfs/objects/{oid[:2]}/{oid[2:4]}/{oid}")


def _seed_snapshot(source: Path, target: Path, manifest: dict, origin: str, branch: str | None = None) -> dict:
  revision = manifest["revision"]
  _seed_git(source, target, revision, origin, branch)
  entries = json.loads(_git(source, "lfs", "ls-files", "--json", revision))["files"] or []
  for item in entries:
    cached = _lfs_cache(target, item["oid"])
    if not cached.exists():
      cached.parent.mkdir(parents=True, exist_ok=True)
      shutil.copyfile(_path(source, item["name"]), cached)
  origins = _module_origins(source, revision) if manifest["submodules"] else {}
  _require(origins.keys() == manifest["submodules"].keys(), "published submodule paths differ from verified Git links")
  children = {path: _seed_snapshot(_path(source, path), _path(target, path), child, origins[path])
              for path, child in manifest["submodules"].items()}
  return {"revision": revision, "origin": origin, "branch": branch, "lfs": entries, "children": children}


def _files_bytes(path: Path) -> int:
  if not path.exists():
    return 0
  return path.stat().st_blocks * 512 + sum(item.lstat().st_blocks * 512 for item in path.rglob("*"))


def _hydrate(root: Path, entries: list[dict]) -> list[str]:
  if not entries:
    return []
  _git(root, "lfs", "install", "--local", "--skip-repo")
  paths = b"\0".join(os.fsencode(entry["name"]) for entry in entries) + b"\0"
  attrs = _git(root, "check-attr", "--stdin", "-z", "filter", input_data=paths).split(b"\0")[:-1]
  _require(len(attrs) == 3 * len(entries), "incomplete LFS attribute inventory")
  overrides = []
  for entry, (name, attribute, value) in zip(entries, zip(attrs[::3], attrs[1::3], attrs[2::3], strict=True), strict=True):
    relative, size, oid = entry["name"], entry["size"], entry["oid"]
    _require(name == os.fsencode(relative) and attribute == b"filter", "unexpected LFS attribute result")
    if value != b"lfs":
      _require(bool(re.fullmatch(r"[\w./-]+", relative, re.ASCII)), "unexpected path in LFS attribute override")
      overrides.append(relative)
    path = _path(root, relative)
    _require(path.is_file() and path.stat().st_size < 1024, "checkout did not contain an LFS pointer")
    pointer = path.read_bytes().splitlines()
    _require(pointer == [LFS_VERSION, f"oid sha256:{oid}".encode(), f"size {size}".encode()], "LFS pointer differs from its known object")
    cached = _lfs_cache(root, oid)
    with cached.open("rb") as stream:
      _require(cached.stat().st_size == size and hashlib.file_digest(stream, "sha256").hexdigest() == oid, "LFS cache digest mismatch")
    shutil.copyfile(cached, path)
  if overrides:
    attributes = root / ".git/info/attributes"
    attributes.parent.mkdir(exist_ok=True)
    attributes.write_text("".join(f"/{path} filter=lfs diff=lfs merge=lfs -text\n" for path in overrides))
  return overrides


def _materialize(root: Path, snapshot: dict) -> dict:
  git_dir = root / ".git"
  _require(git_dir.is_dir() and not git_dir.is_symlink() and not (git_dir / "objects/info/alternates").exists()
           and not (git_dir / "commondir").exists(), "snapshot uses external Git metadata")
  _require(_git(root, "rev-parse", "--is-shallow-repository").strip() == b"true", "expected an exact single-tip Git snapshot")
  _require(_git(root, "rev-parse", "HEAD").decode().strip() == snapshot["revision"], "relocated snapshot lost its exact pin")
  _require(_git(root, "remote", "get-url", "origin").decode().strip() == snapshot["origin"], "snapshot lost its published origin")
  _git(root, "fsck", "--full", "--no-reflogs", "--no-dangling")
  _git(root, "checkout-index", "--all")
  overrides = _hydrate(root, snapshot["lfs"])
  children = {path: _materialize(_path(root, path), child) for path, child in snapshot["children"].items()}
  if children:
    _git(root, "submodule", "init")
  lfs_manifest = sorted((item["name"], item["oid"], item["size"]) for item in snapshot["lfs"])
  cache = _files_bytes(git_dir / "lfs/objects")
  return {"origin": snapshot["origin"], "git_allocated_bytes_excluding_lfs_objects": _files_bytes(git_dir) - cache,
          "lfs_cache_allocated_bytes": cache, "lfs_manifest_sha256": hashlib.sha256(json.dumps(lfs_manifest, separators=(",", ":")).encode()).hexdigest(),
          "attribute_overrides": sorted(overrides), "children": children}


def stage_runtime(source: Path, recovered: Path, branch: str) -> dict:
  expected = inventory(source, branch, "x86_64")
  for name in expected["artifacts"]:
    destination = _path(recovered, name)
    if not destination.exists():
      destination.parent.mkdir(parents=True, exist_ok=True)
      shutil.copy2(_path(source, name), destination)
  _require(inventory(recovered, branch, "x86_64") == expected, "relocated runtime artifacts differ from the verified native build")
  return expected


def _run_shared_runtime(active: Path, branch: str, revision: str, runtime: dict) -> tuple[dict, dict]:
  artifacts = {name: record["sha256"] for name, record in runtime["artifacts"].items()}
  manifest = json.dumps({"build": branch, "revision": revision, "artifacts": artifacts}, sort_keys=True).encode()
  manifest_digest = hashlib.sha256(manifest).hexdigest()
  with (active / RUNTIME_MANIFEST).open("xb") as stream:
    stream.write(manifest)

  root = active.parent
  store = scratch_store(active, branch)
  attempt = BootAttempt(branch, revision, uuid.uuid4().hex)
  with _hold_lock(root / "runtime.lock") as lease:
    initial, identity = run_settings(active, branch, revision, lease, phase="initialize")
    models = run_models(active, attempt, lease, manifest_digest, root / "cache", settings_identity=identity)
    updater = _verify_updater(root, active, branch, revision)
    for key, value in {"UpdateFailedCount": b"1", "UpdaterTargetBranch": branch.encode(), "UpdaterState": b"idle"}.items():
      _require((store.visible / key).read_bytes() == value, f"updater did not publish {key} in the selected settings store")
    reopened, reopened_identity = run_settings(active, branch, revision, lease, phase="resume")
    _require(identity == reopened_identity, "settings directory changed across the model and updater checks")
    _require(all(not (store.visible / key).exists() for key in ("UpdateFailedCount", "UpdaterTargetBranch", "UpdaterState")),
             "manager-start settings checks left stale updater state")
  return updater, {
    "runtime_manifest_sha256": manifest_digest, "model_smoke": models,
    "settings_initialization": initial, "settings_reopen": reopened, "same_settings_directory": True,
    "updater_state_seen_in_store": True, "transient_updater_state_cleared_on_reopen": True,
  }


def tracked_links(root: Path, manifest: dict) -> dict[str, str]:
  revision = manifest["revision"]
  links = {}
  for record in _git(root, "ls-tree", "-rz", revision).split(b"\0"):
    if record.startswith(b"120000 blob "):
      metadata, name = record.split(b"\t", 1)
      links[os.fsdecode(name)] = os.fsdecode(_git(root, "cat-file", "blob", metadata.split()[2].decode()))
  for path, child in manifest["submodules"].items():
    links.update({f"{path}/{name}": target for name, target in tracked_links(_path(root, path), child).items()})
  return links


def prepare_checkout(source: Path, recovered: Path, branch: str, revision: str) -> dict:
  manifest = verify_checkout(source, revision)
  with TemporaryDirectory(prefix="rp75-source-import-", dir=recovered.parent) as scratch:
    prepared = Path(scratch) / "source"
    snapshot = _seed_snapshot(source, prepared, manifest, ORIGIN, branch)
    # Move the metadata and cached objects before materializing any app files.
    prepared.rename(recovered)
  storage = _materialize(recovered, snapshot)
  _require(verify_checkout(recovered, revision) == manifest, "relocated checkout failed recursive or LFS verification")
  _require(_git(recovered, "branch", "--show-current").decode().strip() == branch, "relocated root branch differs")
  _require(not _git(recovered, "diff", "--submodule=diff"), "stock updater's Git diff found changes after offline reconstruction")
  status = _git(recovered, "submodule", "status", "--recursive").splitlines()
  _require(all(line.startswith(b" ") for line in status), "portable Git did not recognize the initialized exact submodules")
  for item in recovered.rglob("*"):
    if item.is_symlink():
      _require(not item.readlink().is_absolute() and item.resolve().is_relative_to(recovered), "tracked link escaped the portable snapshot")
  return {"inventory": manifest, "storage": storage, "allocated_bytes": _files_bytes(recovered), "git_diff_clean": True,
          "initialized_submodules": len(status), "shallow_without_external_objects": True}


def _verify_build(source: Path, parent: Path, branch: str, revision: str, *, native_runtime: bool, shared_runtime: bool) -> dict:
  recovered = parent / "active"
  report = prepare_checkout(source, recovered, branch, revision)
  if not native_runtime:
    return {**report, "updater": _verify_updater(parent, source, branch, revision)}

  runtime = stage_runtime(source, recovered, branch)
  combined_bytes = _files_bytes(recovered)
  _require(not os.path.lexists(recovered / ".overlay_init"), "fresh portable checkout already has an updater canary")
  if shared_runtime:
    updater, report["shared_runtime_smoke"] = _run_shared_runtime(recovered, branch, revision, runtime)
  else:
    updater = _verify_updater(parent, recovered, branch, revision)
  _require(inventory(recovered, branch, "x86_64") == runtime, "runtime or recursive source changed during updater startup")
  _require(not _git(recovered, "diff", "--submodule=diff"), "stock updater left a source diff in the selected app")
  return {**report, "updater": updater, "native_runtime": {
    "allocated_bytes_with_git_and_lfs": combined_bytes, "artifacts": runtime["artifacts"],
    "updater_and_native_params_loaded_from_relocated_app": True,
    "active_root_canary_created_on_start_and_removed_on_offline_check_failure": True,
    "runtime_and_git_verified_after_unmount": True,
  }}


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("checkouts", type=Path, help="parent of the three exact hydrated worktrees")
  parser.add_argument("--native-runtime", action="store_true", help="stage verified Linux x86-64 artifacts and run the updater from the relocated app")
  parser.add_argument("--shared-runtime", action="store_true", help="also run both PC models with the same native settings store as the updater")
  args = parser.parse_args()
  try:
    _require_bench()
    reports = {}
    native_runtime = args.native_runtime or args.shared_runtime
    session_prefix = "rp75-real-app-" if args.shared_runtime else "rp75-portable-run-"
    with TemporaryDirectory(prefix=session_prefix) as session:
      for branch, revision in REVISIONS.items():
        with TemporaryDirectory(prefix="rp75-updater-portable-", dir=session) as scratch:
          reports[branch] = _verify_build(args.checkouts.resolve() / branch, Path(scratch), branch, revision,
                                          native_runtime=native_runtime, shared_runtime=args.shared_runtime)
    scope = "relocated exact Git/LFS source snapshots with isolated native updater startup"
    if args.shared_runtime:
      scope = "exact Git/LFS source, native PC models, settings and stock updater from the same relocated app"
    elif native_runtime:
      scope = "exact local Git/LFS source and inventoried PC artifacts with updater startup from the same relocated app"
    print(json.dumps({"scope": scope, "builds": reports}, indent=2, sort_keys=True))
  except (BenchError, InventoryError, OSError, subprocess.SubprocessError) as exc:
    parser.exit(1, f"RP-75 portable source bench failed: {exc}\n")


if __name__ == "__main__":
  main()
