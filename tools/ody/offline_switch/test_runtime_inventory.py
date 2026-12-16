import hashlib
import importlib
import os
import platform
import shutil
import struct
import sys
from pathlib import Path

import pytest


@pytest.fixture
def inventory_module(monkeypatch):
  monkeypatch.syspath_prepend(str(Path(__file__).resolve().parent))
  return importlib.import_module("runtime_inventory")


def elf_header(machine=183, elf_type=3):
  header = bytearray(64)
  header[:7] = b"\x7fELF\x02\x01\x01"
  struct.pack_into("<HHI", header, 16, elf_type, machine, 1)
  struct.pack_into("<H", header, 52, len(header))
  return bytes(header)


@pytest.mark.parametrize("payload,reason", [
  (elf_header(machine=62), "expected aarch64"),
  (elf_header(elf_type=1), "expected aarch64"),
  (elf_header()[:32], "ELF64"),
  (b"not ELF".ljust(64, b"\0"), "ELF64"),
  (elf_header(), "invalid ELF program header table"),
], ids=["wrong-machine", "relocatable-object", "truncated-header", "invalid-identification", "missing-program-headers"])
def test_invalid_elf_is_rejected_before_readelf(tmp_path, monkeypatch, inventory_module, payload, reason):
  path = tmp_path / "invalid-native"
  path.write_bytes(payload)

  def unexpected_readelf(*args, **kwargs):
    pytest.fail("invalid input reached readelf")

  monkeypatch.setattr(inventory_module.subprocess, "run", unexpected_readelf)
  with pytest.raises(inventory_module.InventoryError, match=reason):
    inventory_module._native_metadata(path, "aarch64")


@pytest.mark.skipif(sys.platform != "linux" or platform.machine() != "x86_64" or shutil.which("readelf") is None,
                    reason="uses the host Linux x86_64 Python binary and GNU readelf")
def test_native_metadata_from_real_x86_executable(inventory_module):
  metadata = inventory_module._native_metadata(Path(sys.executable).resolve(), "x86_64")

  assert metadata["machine"] == "x86_64"
  assert isinstance(metadata["needed"], list)
  assert isinstance(metadata["search_paths"], list)


@pytest.mark.parametrize("payload", [b"", b"version https://git-lfs.github.com/spec/v1\noid sha256:" + b"a" * 64 + b"\nsize 1\n"],
                         ids=["empty", "lfs-pointer"])
def test_artifact_rejects_empty_file_or_lfs_pointer(tmp_path, inventory_module, payload):
  name = "model.pkl"
  (tmp_path / name).write_bytes(payload)

  with pytest.raises(inventory_module.InventoryError, match="empty artifact or LFS pointer"):
    inventory_module._read_artifact(tmp_path, name)


@pytest.mark.skipif(os.name == "nt", reason="requires permission to create a symbolic link")
def test_artifact_rejects_symlink_even_to_regular_file(tmp_path, inventory_module):
  target = tmp_path / "actual-model.pkl"
  target.write_bytes(b"model bytes")
  link = tmp_path / "model.pkl"
  link.symlink_to(target.name)

  with pytest.raises(inventory_module.InventoryError, match="missing regular artifact"):
    inventory_module._read_artifact(tmp_path, link.name)


def test_artifact_reports_content_size_and_sha256(tmp_path, inventory_module):
  artifact = tmp_path / "model.pkl"
  content = b"model bytes"
  artifact.write_bytes(content)

  path, metadata = inventory_module._read_artifact(tmp_path, artifact.name)

  assert path == artifact
  assert metadata == {"bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
