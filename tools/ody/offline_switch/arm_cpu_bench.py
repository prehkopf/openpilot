"""Run the pinned Msgq C++ and Python tests under an isolated AArch64 CPU emulator."""

import argparse
import json
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from arm_python_checks import RESULT_PREFIX
from run_source_bench import REVISIONS
from runtime_inventory import _native_metadata, _read_artifact
from source_inventory import InventoryError, _git, verify_checkout


MSGQ_SOURCES = ("ipc.cc", "event.cc", "impl_msgq.cc", "impl_fake.cc", "msgq.cc")
VISIONIPC_SOURCES = tuple(f"visionipc/{name}.cc" for name in ("visionipc", "visionipc_server", "visionipc_client", "visionbuf"))
CLEAN_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}


def _checked(command: list[str], *, env: dict = CLEAN_ENV, cwd: Path | None = None) -> str:
  result = subprocess.run(command, env=env, cwd=cwd, capture_output=True, text=True, timeout=90, check=False)
  if result.returncode:
    raise InventoryError(f"{Path(command[0]).name} exited {result.returncode}\n{result.stdout}\n{result.stderr}")
  return result.stdout


def _compile(toolchain: Path, msgq: Path, sources: list[Path], output: Path, options: list[str]) -> None:
  compiler = toolchain / "usr/bin/aarch64-linux-gnu-g++-13"
  binutils_env = dict(CLEAN_ENV, LD_LIBRARY_PATH=str(toolchain / "usr/lib/x86_64-linux-gnu"))
  _checked([str(compiler), f"--sysroot={toolchain}", "-std=c++17", "-mcpu=cortex-a57", "-O2", "-pthread", "-fPIC",
            f"-ffile-prefix-map={msgq}=msgq_repo", "-I", str(msgq), *options, *map(str, sources), "-o", str(output)], env=binutils_env)


def _qemu(toolchain: Path) -> list[str]:
  return [str(toolchain / "usr/bin/qemu-aarch64-static"), "-cpu", "cortex-a57", "-L", str(toolchain / "usr/aarch64-linux-gnu")]


def _run_guest(build: Path, toolchain: Path, python_root: Path, script: Path, args: list[str], *, env: dict = CLEAN_ENV) -> str:
  shared_memory, sockets = build / "shm", build / "sockets"
  shared_memory.mkdir(exist_ok=True)
  sockets.mkdir(exist_ok=True)
  mount_commands = """
mount --bind "$1" /dev/shm
test /dev/shm -ef "$1"
mount --bind "$2" /tmp
test /tmp -ef "$2"
shift 2
exec "$@"
"""
  return _checked(["unshare", "--mount", "--net", "--ipc", "--pid", "--fork", "--kill-child=SIGKILL", "--propagation", "private", "--",
                   "/bin/sh", "-ec", mount_commands, "rp75-arm-python", str(shared_memory), str(sockets), *_qemu(toolchain),
                   str(python_root / "bin/python3.12"), "-I", "-B", str(script.resolve()), *args], env=env)


def _guest_summary(output: str, prefix: str) -> dict:
  matches = [line.removeprefix(prefix) for line in output.splitlines() if line.startswith(prefix)]
  if len(matches) != 1:
    raise InventoryError(f"AArch64 guest returned without a unique result\n{output}")
  return json.loads(matches[0])


def _test(build: Path, checkout: Path, toolchain: Path) -> dict:
  msgq = checkout / "msgq_repo"
  executable = build / "msgq-tests-aarch64"
  _compile(toolchain, msgq, [msgq / "msgq" / name for name in (*MSGQ_SOURCES, "msgq_tests.cc")], executable, [])
  _, artifact = _read_artifact(build, executable.name)
  artifact.update(_native_metadata(executable, "aarch64"))
  if artifact["interpreter"] != "/lib/ld-linux-aarch64.so.1" or artifact["search_paths"]:
    raise InventoryError("unexpected loader or library search path in Msgq test executable")

  # Upstream tests use a fixed /dev/shm filename. Mount private scratch before executing them.
  shared_memory = build / "shm"
  shared_memory.mkdir()
  output = _checked(["unshare", "--mount", "--net", "--propagation", "private", "--", "/bin/sh", "-ec",
                     'mount --bind "$1" /dev/shm; test /dev/shm -ef "$1"; shift; exec "$@"', "rp75-msgq",
                     str(shared_memory), *_qemu(toolchain), str(executable)])
  return {"artifact": artifact, "test_output": output.splitlines()}


def _test_python(build: Path, checkout: Path, toolchain: Path, python_root: Path) -> dict:
  msgq = checkout / "msgq_repo"
  for entry in _git(msgq, "ls-files", "-z", "--", "msgq").decode().split("\0"):
    if entry.endswith(".py"):
      destination = build / entry
      destination.parent.mkdir(parents=True, exist_ok=True)
      shutil.copyfile(msgq / entry, destination)

  binaries = {}
  for module, extra_sources in (("ipc_pyx", ()), ("visionipc/visionipc_pyx", VISIONIPC_SOURCES)):
    generated = build / (Path(module).name + ".cpp")
    _checked([sys.executable, "-I", "-B", "-m", "cython", "--cplus", "-3", "-o", str(generated), f"msgq/{module}.pyx"], cwd=msgq)
    relative = f"msgq/{module}.so"
    extension = build / relative
    _compile(toolchain, msgq, [generated, *[msgq / "msgq" / name for name in (*MSGQ_SOURCES, *extra_sources)]], extension,
             ["-shared", "-I", str(python_root / "include/python3.12"), f"-ffile-prefix-map={build}=rp75-arm-build"])
    _, artifact = _read_artifact(build, relative)
    artifact.update(_native_metadata(extension, "aarch64"))
    entry_point = f"PyInit_{Path(module).name}"
    symbols = _checked(["readelf", "--wide", "--dyn-syms", str(extension)])
    if not any(line.endswith(f" {entry_point}") and " FUNC " in line and " UND " not in line for line in symbols.splitlines()):
      raise InventoryError(f"missing AArch64 Python entry point: {entry_point}")
    if artifact["interpreter"] or artifact["search_paths"]:
      raise InventoryError(f"unexpected loader or library search path in {relative}")
    binaries[relative] = {"entry_point": entry_point, **artifact}

  output = _run_guest(build, toolchain, python_root, Path(__file__).with_name("arm_python_checks.py"), [str(build)])
  return {"extensions": binaries, "upstream_tests": _guest_summary(output, RESULT_PREFIX)}


def run(root: Path, toolchain: Path, python_root: Path | None = None) -> dict:
  if platform.system() != "Linux" or platform.machine() != "x86_64" or Path("/AGNOS").exists():
    raise InventoryError("the AArch64 CPU bench requires an off-device Linux x86 host")
  root, toolchain = root.resolve(), toolchain.resolve()
  checks = {}
  if python_root is not None:
    python_root = python_root.resolve()
    cython = _checked([sys.executable, "-I", "-B", "-c", "import Cython; print(Cython.__version__)"]).strip()
    if cython != "3.3.0":
      raise InventoryError("the pinned Python extensions require Cython 3.3.0")
  with TemporaryDirectory(prefix="rp75-arm-msgq-", dir=toolchain.parent if python_root else None) as scratch:
    for name, revision in REVISIONS.items():
      checkout = root / name
      source = verify_checkout(checkout, revision)
      build = Path(scratch) / name
      build.mkdir()
      checks[name] = {"revision": revision, "msgq_revision": source["submodules"]["msgq_repo"]["revision"], **_test(build, checkout, toolchain)}
      if python_root is not None:
        checks[name]["python"] = _test_python(build, checkout, toolchain, python_root)
  scope = "Ubuntu AArch64 userland and pinned native Msgq C++ unit suite under QEMU Cortex-A57"
  if python_root is not None:
    scope += " with CPython Msgq and generic CPU VisionIPC tests"
  return {"scope": scope, "builds": checks}


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("root", type=Path, help="directory containing the three exact hydrated worktrees")
  parser.add_argument("toolchain", type=Path, help="isolated Ubuntu ARM cross-toolchain tree with QEMU user mode")
  parser.add_argument("--python-root", type=Path, help="isolated AArch64 CPython 3.12 runtime and headers")
  args = parser.parse_args()
  try:
    report = run(args.root, args.toolchain, args.python_root)
  except (InventoryError, OSError, subprocess.TimeoutExpired) as exc:
    parser.exit(1, f"AArch64 CPU bench failed: {exc}\n")
  print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
  main()
