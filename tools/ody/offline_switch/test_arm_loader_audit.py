import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tools.ody.offline_switch import arm_loader_audit as loader


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="requires Linux symlinks and ELF tooling")
TOOLCHAIN = os.environ.get("RP75_ARM_TOOLCHAIN")


def test_guest_absolute_and_relative_symlinks_stay_in_image(tmp_path):
  lib = tmp_path / "usr/lib"
  lib.mkdir(parents=True)
  (tmp_path / "lib").symlink_to("/usr/lib")
  (lib / "real.so").touch()
  (lib / "alias.so").symlink_to("real.so")
  assert loader._canonical(tmp_path, "/lib/alias.so") == lib / "real.so"
  (lib / "outside.so").symlink_to("../../../usr/lib/real.so")
  with pytest.raises(loader.InventoryError, match="escape its root"):
    loader._canonical(tmp_path, "/lib/outside.so")
  (lib / "loop.so").symlink_to("loop.so")
  with pytest.raises(loader.InventoryError, match="too many symlink traversals"):
    loader._canonical(tmp_path, "/lib/loop.so")


def test_audit_rejects_ambiguous_loader_path_before_inspecting_the_host(tmp_path, monkeypatch):
  for kind in ("lib", "other"):
    directory = tmp_path / kind
    directory.mkdir()
    (directory / "ld-linux-aarch64.so.1").write_text(kind)
  metadata = {"machine": "aarch64", "interpreter": None, "search_paths": [], "version_needs": {}, "needed": []}
  monkeypatch.setattr(loader, "_native_metadata", lambda *args: metadata)
  with pytest.raises(loader.InventoryError, match="multiple distinct providers"):
    loader.audit(tmp_path, ["/lib", "/other"], {"fixture": metadata})


@pytest.mark.skipif(TOOLCHAIN is None, reason="requires the isolated Ubuntu ARM toolchain")
def test_published_bench_measurements_resolve_against_ubuntu_control():
  root = Path(TOOLCHAIN) / "usr/aarch64-linux-gnu"
  inputs, _ = loader._bench_inputs(Path(loader.__file__).parent)
  result = loader.audit(root, ["/lib"], inputs)
  assert len(result["artifacts"]) == 12
  assert set(result["providers"]) == {"libc.so.6", "libm.so.6", "libstdc++.so.6", "libgcc_s.so.1", "ld-linux-aarch64.so.1"}
  assert "GLIBC_2.38" in result["artifacts"]["ody-dev/libparams_c.so"]["version_needs"]["libc.so.6"]
  assert "GLIBCXX_3.4.32" in result["artifacts"]["ody-dev/msgq-tests-aarch64"]["version_needs"]["libstdc++.so.6"]


@pytest.mark.skipif(TOOLCHAIN is None, reason="requires the isolated Ubuntu ARM toolchain")
def test_compiled_aarch64_transitive_version_fault(tmp_path):
  toolchain = Path(TOOLCHAIN)
  image = tmp_path / "sysroot"
  lib = image / "lib"
  lib.mkdir(parents=True)
  shutil.copy2(toolchain / "usr/aarch64-linux-gnu/lib/ld-linux-aarch64.so.1", lib)
  compiler = toolchain / "usr/bin/aarch64-linux-gnu-gcc-13"

  def build(output, code, *options):
    source = tmp_path / "fixture.c"
    source.write_text(code)
    env = dict(loader.ENV, LD_LIBRARY_PATH=str(toolchain / "usr/lib/x86_64-linux-gnu"))
    subprocess.run([str(compiler), f"--sysroot={toolchain}", "-fPIC", "-shared", "-nostdlib", "-Wl,--no-undefined",
                    str(source), "-o", str(output), *options], env=env, capture_output=True, check=True, timeout=20)

  versions = tmp_path / "versions.map"
  versions.write_text("FIXTURE_2 { global: base; local: *; };\n")
  base_options = ("-Wl,-soname,libbase.so.1", f"-Wl,--version-script={versions}")
  base = lib / "libbase.so.1"
  build(base, "int base(void) { return 2; }", *base_options)
  build(lib / "libmiddle.so.1", "extern int base(void); int middle(void) { return base(); }",
        "-Wl,-soname,libmiddle.so.1", f"-L{lib}", "-l:libbase.so.1")
  entry = tmp_path / "entry.so"
  build(entry, "extern int middle(void); int entry(void) { return middle(); }", f"-L{lib}", "-l:libmiddle.so.1")
  metadata = loader._native_metadata(entry, "aarch64")
  _, digest = loader._read_artifact(tmp_path, "entry.so")
  artifacts = {"entry.so": {**metadata, **digest}}

  good = loader.audit(image, ["/lib"], artifacts)
  assert good["providers"]["libmiddle.so.1"]["version_needs"] == {"libbase.so.1": ["FIXTURE_2"]}
  versions.write_text("FIXTURE_1 { global: base; local: *; };\n")
  build(base, "int base(void) { return 1; }", *base_options)
  with pytest.raises(loader.InventoryError, match="libmiddle.so.1 needs version nodes missing from libbase.so.1: FIXTURE_2"):
    loader.audit(image, ["/lib"], artifacts)
  base.rename(tmp_path / "libbase-old.so.1")
  with pytest.raises(loader.InventoryError, match="missing provider in declared library directories: libbase.so.1"):
    loader.audit(image, ["/lib"], artifacts)
  shutil.copy2("/bin/true", base)
  with pytest.raises(loader.InventoryError, match="expected aarch64 executable or shared library"):
    loader.audit(image, ["/lib"], artifacts)
