"""Run the pinned native Msgq C++ tests under an isolated AArch64 CPU emulator."""

import argparse
import json
import platform
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from run_source_bench import REVISIONS
from runtime_inventory import _native_metadata, _read_artifact
from source_inventory import InventoryError, verify_checkout


MSGQ_SOURCES = ("ipc.cc", "event.cc", "impl_msgq.cc", "impl_fake.cc", "msgq.cc")
CLEAN_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}


def _checked(command: list[str], *, env: dict = CLEAN_ENV) -> str:
  result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=90, check=False)
  if result.returncode:
    raise InventoryError(f"{Path(command[0]).name} exited {result.returncode}\n{result.stdout}\n{result.stderr}")
  return result.stdout


def _test(build: Path, checkout: Path, toolchain: Path) -> dict:
  msgq = checkout / "msgq_repo"
  compiler = toolchain / "usr/bin/aarch64-linux-gnu-g++-13"
  binutils_env = dict(CLEAN_ENV, LD_LIBRARY_PATH=str(toolchain / "usr/lib/x86_64-linux-gnu"))
  executable = build / "msgq-tests-aarch64"
  _checked([str(compiler), f"--sysroot={toolchain}", "-std=c++17", "-mcpu=cortex-a57", "-O2", "-pthread", "-fPIC",
            f"-ffile-prefix-map={msgq}=msgq_repo", "-I", str(msgq),
            *[str(msgq / "msgq" / source) for source in (*MSGQ_SOURCES, "msgq_tests.cc")], "-o", str(executable)], env=binutils_env)
  _, artifact = _read_artifact(build, executable.name)
  artifact.update(_native_metadata(executable, "aarch64"))
  if artifact["interpreter"] != "/lib/ld-linux-aarch64.so.1" or artifact["search_paths"]:
    raise InventoryError("unexpected loader or library search path in Msgq test executable")

  # Upstream tests use a fixed /dev/shm filename. Mount private scratch before executing them.
  shared_memory = build / "shm"
  shared_memory.mkdir()
  output = _checked(["unshare", "--mount", "--net", "--propagation", "private", "--", "/bin/sh", "-ec",
                     'mount --bind "$1" /dev/shm; test /dev/shm -ef "$1"; shift; exec "$@"', "rp75-msgq",
                     str(shared_memory), str(toolchain / "usr/bin/qemu-aarch64-static"), "-cpu", "cortex-a57",
                     "-L", str(toolchain / "usr/aarch64-linux-gnu"), str(executable)])
  return {"artifact": artifact, "test_output": output.splitlines()}


def run(root: Path, toolchain: Path) -> dict:
  if platform.system() != "Linux" or platform.machine() != "x86_64" or Path("/AGNOS").exists():
    raise InventoryError("the AArch64 CPU bench requires an off-device Linux x86 host")
  root, toolchain = root.resolve(), toolchain.resolve()
  checks = {}
  with TemporaryDirectory(prefix="rp75-arm-msgq-") as scratch:
    for name, revision in REVISIONS.items():
      checkout = root / name
      source = verify_checkout(checkout, revision)
      build = Path(scratch) / name
      build.mkdir()
      checks[name] = {"revision": revision, "msgq_revision": source["submodules"]["msgq_repo"]["revision"], **_test(build, checkout, toolchain)}
  return {"scope": "Ubuntu AArch64 userland and pinned native Msgq C++ unit suite under QEMU Cortex-A57", "builds": checks}


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("root", type=Path, help="directory containing the three exact hydrated worktrees")
  parser.add_argument("toolchain", type=Path, help="isolated Ubuntu ARM cross-toolchain tree with QEMU user mode")
  args = parser.parse_args()
  try:
    report = run(args.root, args.toolchain)
  except (InventoryError, OSError, subprocess.TimeoutExpired) as exc:
    parser.exit(1, f"AArch64 CPU bench failed: {exc}\n")
  print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
  main()
