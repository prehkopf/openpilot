import os
import subprocess

import pytest

from tools.ody.offline_switch import source_inventory


def git(root, *args):
  return subprocess.check_output(
    ["git", "-C", str(root), "-c", "user.name=Inventory Test", "-c", "user.email=inventory@example.invalid",
     "-c", "commit.gpgsign=false", *args],
    env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull},
    stderr=subprocess.PIPE,
  )


def commit(root):
  git(root, "commit", "--quiet", "-m", "fixture")
  return git(root, "rev-parse", "HEAD").decode().strip()


def init_repository(root):
  root.mkdir(parents=True)
  git(root, "init", "--quiet")
  (root / "main.txt").write_text("committed source\n", encoding="utf-8")
  git(root, "add", "main.txt")
  return commit(root)


def add_gitlink(root, name, revision):
  git(root, "config", "-f", ".gitmodules", f"submodule.{name}.path", name)
  git(root, "config", "-f", ".gitmodules", f"submodule.{name}.url", f"./{name}")
  git(root, "add", ".gitmodules")
  git(root, "update-index", "--add", "--cacheinfo", f"160000,{revision},{name}")
  return commit(root)


def test_exact_revisions_include_nested_gitlinks(tmp_path):
  root = tmp_path / "checkout"
  init_repository(root)
  child_name = "plugins/child repo"
  child = root / child_name
  init_repository(child)
  grandchild_name = "model-data"
  grandchild_revision = init_repository(child / grandchild_name)
  child_revision = add_gitlink(child, grandchild_name, grandchild_revision)
  revision = add_gitlink(root, child_name, child_revision)

  actual = source_inventory.verify_checkout(root, revision)

  assert actual["revision"] == revision
  assert actual["lfs_files"] == actual["lfs_bytes"] == 0
  assert set(actual["submodules"]) == {child_name}
  child_result = actual["submodules"][child_name]
  assert child_result["revision"] == child_revision
  assert set(child_result["submodules"]) == {grandchild_name}
  grandchild_result = child_result["submodules"][grandchild_name]
  assert grandchild_result["revision"] == grandchild_revision
  assert grandchild_result["submodules"] == {}


@pytest.mark.parametrize("empty_directory", [False, True])
def test_missing_gitlink_checkout_rejects_git_ascending_into_parent(tmp_path, empty_directory):
  root = tmp_path / "checkout"
  init_repository(root)
  child_revision = init_repository(tmp_path / "child-source")
  child_name = "child"
  revision = add_gitlink(root, child_name, child_revision)
  if empty_directory:
    (root / child_name).mkdir()
    assert os.fsdecode(git(root / child_name, "rev-parse", "--show-toplevel").strip()) == str(root)

  with pytest.raises(source_inventory.InventoryError):
    source_inventory.verify_checkout(root, revision)


def test_wrong_child_revision_is_rejected(tmp_path):
  root = tmp_path / "checkout"
  init_repository(root)
  child_name = "child"
  child = root / child_name
  child_revision = init_repository(child)
  revision = add_gitlink(root, child_name, child_revision)
  (child / "main.txt").write_text("another commit\n", encoding="utf-8")
  git(child, "add", "main.txt")
  assert commit(child) != child_revision

  with pytest.raises(source_inventory.InventoryError):
    source_inventory.verify_checkout(root, revision)


@pytest.mark.parametrize("stage_change", [False, True])
def test_dirty_tracked_source_is_rejected(tmp_path, stage_change):
  root = tmp_path / "checkout"
  revision = init_repository(root)
  (root / "main.txt").write_text("local modification\n", encoding="utf-8")
  if stage_change:
    git(root, "add", "main.txt")

  with pytest.raises(source_inventory.InventoryError):
    source_inventory.verify_checkout(root, revision)


@pytest.mark.parametrize("index_flag", ["--assume-unchanged", "--skip-worktree"])
def test_git_index_flags_cannot_hide_modified_tracked_source(tmp_path, index_flag):
  root = tmp_path / "checkout"
  revision = init_repository(root)
  git(root, "update-index", index_flag, "--", "main.txt")
  (root / "main.txt").write_text("modification hidden from git status\n", encoding="utf-8")
  assert git(root, "status", "--porcelain") == b""

  with pytest.raises(source_inventory.InventoryError):
    source_inventory.verify_checkout(root, revision)


@pytest.fixture
def lfs_checkout(tmp_path):
  root = tmp_path / "checkout"
  init_repository(root)
  git(root, "lfs", "install", "--local", "--skip-repo", "--skip-smudge")
  names = ("front image.lfs", "wide image.lfs")
  payload = bytes(range(256))
  (root / ".gitattributes").write_text("*.lfs filter=lfs diff=lfs merge=lfs -text\n", encoding="utf-8")
  for name in names:
    (root / name).write_bytes(payload)
  git(root, "add", "--", ".gitattributes", *names)
  revision = commit(root)
  assert git(root, "show", f"HEAD:{names[0]}") == git(root, "show", f"HEAD:{names[1]}")
  return root, revision, names, payload


def test_duplicate_lfs_pointer_paths_are_counted_individually(lfs_checkout):
  root, revision, names, payload = lfs_checkout

  actual = source_inventory.verify_checkout(root, revision)

  assert actual["lfs_files"] == len(names)
  assert actual["lfs_bytes"] == len(names) * len(payload)


@pytest.mark.parametrize("failure", ["missing", "pointer-only", "same-size tampered"])
def test_each_lfs_path_must_contain_its_exact_payload(lfs_checkout, failure):
  root, revision, names, payload = lfs_checkout
  target = root / names[1]
  # Make this test depend on file integrity even when Git reports a clean tree.
  git(root, "update-index", "--assume-unchanged", "--", names[1])
  if failure == "missing":
    target.unlink()
  elif failure == "pointer-only":
    target.write_bytes(git(root, "show", f"HEAD:{names[1]}"))
  else:
    target.write_bytes(b"!" + payload[1:])

  with pytest.raises(source_inventory.InventoryError):
    source_inventory.verify_checkout(root, revision)
