"""Cut a network-disabled QEMU guest at RP-75 ext4 durability boundaries."""

import argparse
import gzip
import hashlib
import json
import os
import platform
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from bench import AGNOS_MANIFEST, PANDA_APP, PANDA_BOOTSTUB, BenchError
from panda_firmware import verify_h7
from powercut_guest import BASELINE, CUTS, PLATFORM_REPLAY_REFUSALS
from powercut_settings import MODEM, NATIVE_LIBRARY, PARAMS_WRAPPER
from run_source_bench import PLATFORM_FILES, REVISIONS
from source_inventory import InventoryError, verify_checkout


INIT = """#!/bin/busybox sh
set -eu
b=/bin/busybox
$b mount -t proc proc /proc
$b mount -t devtmpfs devtmpfs /dev
for item in $($b cat /proc/cmdline); do
  case "$item" in
    rpjob=*) job=${item#rpjob=} ;;
    rpcandidate=*) candidate=${item#rpcandidate=} ;;
    rpcut=*) cut=${item#rpcut=} ;;
    rpprior=*) prior=${item#rpprior=} ;;
    rpcapacity=*) capacity=${item#rpcapacity=} ;;
    rpplatform=*) platform=${item#rpplatform=} ;;
  esac
done
for x in 1 2 3 4 5; do [ -b /dev/sda ] && break; $b sleep 1; done
$b mount -t ext4 -o commit=60 /dev/sda /state
if $b dmesg | $b grep -q 'EXT4-fs.*recovery complete'; then
  echo RP75_EXT4_REPLAY
fi
runner='import sys; sys.path.insert(0, "/rp75"); from powercut_guest import main; main()'
if ! /opt/python/bin/python3.12 -I -B -c "$runner" "$job" "$candidate" "$cut" "$prior" "$capacity" "$platform"; then
  echo RP75_GUEST_FAILED
  $b poweroff -f
  exit 1
fi
$b umount /state
echo RP75_GUEST_CLEAN
$b poweroff -f
"""
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
PAYLOADS = ("settings_profile.json", "openpilot/common/params_keys.h", "launch_chffrplus.sh", NATIVE_LIBRARY, PARAMS_WRAPPER, MODEM,
            PLATFORM_FILES[AGNOS_MANIFEST])
LINK_PAYLOADS = ("openpilot/system/hardware/comma/agnos.json", "system/hardware/tici/agnos.json")


def _sha(file: Path) -> str:
  with file.open("rb") as stream:
    return hashlib.file_digest(stream, "sha256").hexdigest()


def _stage_python(root: Path, native_libraries: tuple[Path, ...]) -> None:
  distribution = Path(sys.base_prefix).resolve()
  binary = Path(sys.executable).resolve()
  interpreter = root / "opt/python/bin/python3.12"
  interpreter.parent.mkdir(parents=True)
  shutil.copy2(binary, interpreter)
  libname = f"python{sys.version_info.major}.{sys.version_info.minor}"
  library = distribution / "lib" / libname
  shutil.copytree(library, root / "opt/python/lib" / libname, symlinks=True,
                  ignore=shutil.ignore_patterns("site-packages", "__pycache__", "test", "tkinter", "ensurepip"))
  for lib in (distribution / "lib").glob("libpython*.so*"):
    shutil.copy2(lib, root / "opt/python/lib" / lib.name, follow_symlinks=False)
  required_extensions = ("_ctypes", "_hashlib", "_uuid", "fcntl", "_struct", "_datetime", "_json", "select", "math", "_socket")
  dependencies = set()
  for native in (binary, *native_libraries, *[file for ext in required_extensions for file in (library / "lib-dynload").glob(f"{ext}.*.so")]):
    result = subprocess.check_output(["ldd", str(native)], env=ENV, text=True)
    if "not found" in result:
      raise BenchError(f"unresolved guest library dependency: {native.name}")
    dependencies.update(re.findall(r"(?:=>\s+|^\s*)(/\S+)\s+\(0x", result, re.M))
  for name in sorted(dependencies):
    source = Path(name).resolve()
    if source.is_relative_to(distribution):
      continue
    target = root / name.lstrip("/")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def _archive(root: Path, output: Path) -> None:
  with output.open("xb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as archive:
    def entry(inode: int, name: str, mode: int, payload: bytes) -> None:
      encoded = os.fsencode(name) + b"\0"
      header = "070701" + "".join(f"{part:08x}" for part in (inode, mode, 0, 0, 1, 0, len(payload), 0, 0, 0, 0, len(encoded), 0))
      archive.write(header.encode() + encoded + bytes((-110 - len(encoded)) % 4))
      archive.write(payload + bytes(-len(payload) % 4))

    for inode, path in enumerate(sorted(root.rglob("*")), 1):
      mode = path.lstat().st_mode
      data = b""
      if stat.S_ISLNK(mode):
        if not path.resolve().is_relative_to(root):
          raise BenchError(f"initramfs symlink leaves scratch: {path.relative_to(root)}")
        data = os.fsencode(os.readlink(path))
      elif stat.S_ISREG(mode):
        data = path.read_bytes()
      elif not stat.S_ISDIR(mode):
        raise BenchError(f"unsupported initramfs entry: {path.relative_to(root)}")
      entry(inode, path.relative_to(root).as_posix(), mode, data)
    entry(0, "TRAILER!!!", 0, b"")


def _initramfs(scratch: Path, tools: Path, checkouts: Path, *, platform_guarded: bool = False) -> tuple[Path, dict]:
  root = scratch / "initramfs"
  root.mkdir()
  for name in ("bin", "dev", "proc", "state", "tmp"):
    (root / name).mkdir()
  (root / "data/params").mkdir(parents=True)
  shutil.copy2(tools / "usr/bin/busybox", root / "bin/busybox")
  (root / "init").write_text(INIT)
  (root / "init").chmod(0o755)
  _stage_python(root, tuple(checkouts / name / NATIVE_LIBRARY for name in REVISIONS))
  bench = root / "rp75"
  sealed = bench / "sealed"
  sealed.mkdir(parents=True)
  for name in ("bench.py", "app_exchange.py", "powercut_guest.py", "powercut_settings.py", "panda_firmware.py", "source_inventory.py"):
    shutil.copy2(Path(__file__).with_name(name), bench / name)

  bundles = {}
  for name, revision in REVISIONS.items():
    checkout = checkouts / name
    verify_checkout(checkout, revision)
    target = sealed / name
    for relative, source in {**{path: path for path in PAYLOADS}, **PLATFORM_FILES}.items():
      destination = target / relative
      destination.parent.mkdir(parents=True, exist_ok=True)
      shutil.copy2(checkout / source, destination)
    links = {relative: os.readlink(checkout / relative) for relative in LINK_PAYLOADS}
    for relative, link_target in links.items():
      destination = target / relative
      destination.parent.mkdir(parents=True, exist_ok=True)
      destination.symlink_to(link_target)
    firmware = verify_h7(checkout / "panda", (target / PANDA_APP).read_bytes(), (target / PANDA_BOOTSTUB).read_bytes())
    (target / "identity.json").write_text(json.dumps({"name": name, "revision": revision}, sort_keys=True))
    files = {file.relative_to(target).as_posix(): file for file in target.rglob("*") if not file.is_symlink() and file.is_file()}
    bundles[name] = {"revision": revision, "files": {path: _sha(file) for path, file in files.items()}, "links": links,
                     "modes": {path: stat.S_IMODE(file.stat().st_mode) for path, file in files.items()}}
    if platform_guarded:
      bundles[name]["platform_expectation"] = {key: firmware[key] for key in ("app_signature_sha256", "bootstub_sha256")}
  (sealed / "bundles.json").write_text(json.dumps(bundles, sort_keys=True))
  output = scratch / "guest.cpio.gz"
  _archive(root, output)
  return output, bundles


def _guest(tools: Path, kernel: Path, initramfs: Path, disk: Path, job: str, candidate: str, cut: str, prior: str,
           *, pressure: bool = False, platform_guarded: bool = False) -> dict:
  if not disk.is_file() or disk.is_symlink() or not disk.resolve().is_relative_to(initramfs.parent.resolve()):
    raise BenchError("guest disk must be a disposable regular file")
  drive_path = str(disk).replace(",", ",,")
  libs = tools / "usr/lib/x86_64-linux-gnu"
  capacity = "low-space" if pressure else "standard"
  guard = "guarded" if platform_guarded else "none"
  cmdline = " ".join(("console=ttyS0 rdinit=/init panic=1 loglevel=4", f"rpjob={job}", f"rpcandidate={candidate}", f"rpcut={cut}",
                      f"rpprior={prior}", f"rpcapacity={capacity}", f"rpplatform={guard}"))
  args = [str(tools / "usr/bin/qemu-system-x86_64"), "-machine", "pc,accel=tcg", "-m", "512", "-smp", "1", "-nodefaults", "-nic", "none",
          "-display", "none", "-monitor", "none", "-serial", "stdio", "-no-reboot", "-L", str(tools / "usr/share/qemu"),
          "-bios", str(tools / "usr/share/seabios/bios-256k.bin"), "-kernel", str(kernel), "-initrd", str(initramfs), "-append", cmdline,
          "-drive", f"file={drive_path},if=ide,format=raw,cache=none"]
  env = dict(ENV, LD_LIBRARY_PATH=str(libs), QEMU_MODULE_DIR=str(libs / "qemu"))
  guest = subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
  assert guest.stdout is not None
  messages = []
  pending = b""
  deadline = time.monotonic() + 60
  try:
    with selectors.DefaultSelector() as monitor:
      monitor.register(guest.stdout, selectors.EVENT_READ)
      while time.monotonic() < deadline:
        if not monitor.select(max(0, deadline - time.monotonic())):
          break
        data = os.read(guest.stdout.fileno(), 65536)
        if not data:
          break
        *lines, pending = (pending + data).split(b"\n")
        for raw in lines:
          line = raw.decode(errors="replace").strip()
          messages.append(line)
          if line == "RP75_GUEST_FAILED":
            raise BenchError(f"guest {job} failed for {prior} to {candidate} at {cut}\n" + "\n".join(messages[-25:]))
          if line.startswith("RP75_CUT "):
            observed = json.loads(line.removeprefix("RP75_CUT "))
            expected = ({"phase": cut, "build": candidate} if job == "cut" else {"phase": "receipt", "build": BASELINE})
            if job not in ("cut", "cut-recovery") or observed != expected:
              raise BenchError(f"unexpected guest fault checkpoint: {observed}")
            guest.kill()
            if guest.wait(timeout=10) != -signal.SIGKILL:
              raise BenchError("emulator did not stop at the requested power-cut boundary")
            return observed
          if line == "RP75_GUEST_CLEAN":
            if job == "initialize" and "RP75_INITIALIZED" in messages:
              return {}
            reports = [item.removeprefix("RP75_RECOVERED ") for item in messages if item.startswith("RP75_RECOVERED ")]
            if job not in ("verify", "verify-recovery") or len(reports) != 1 or "RP75_EXT4_REPLAY" not in messages:
              raise BenchError("guest did not report journal recovery and verification\n" + "\n".join(messages[-18:]))
            result = json.loads(reports[0])
            fields = {"active_after_replay", "selection_after_replay", "pending_after_replay", "recovered", "settings_after_replay",
                      "fixed_path_reader_matched", "settings_alias_closed", "sealed_payloads_verified", "unsafe_recovery_refused", "kernel"}
            if pressure:
              fields.add("storage_pressure")
            if platform_guarded:
              fields.add("platform_replay_checks")
              expected = {"fresh_guest_boot_observed": True, "refused_without_journal_or_app_change": list(PLATFORM_REPLAY_REFUSALS),
                          "recovered_with_fresh_matching_observation": True}
              if result.get("platform_replay_checks") != expected:
                raise BenchError("guest did not report every platform replay barrier")
            if result.keys() != fields:
              raise BenchError("unexpected guest recovery report fields")
            return {**result, "ext4_journal_replayed": True}
    raise BenchError("guest did not reach the requested checkpoint\n" + "\n".join(messages[-18:]))
  finally:
    if guest.poll() is None:
      guest.kill()
      guest.wait()
    guest.stdout.close()


def run(checkouts: Path, tools: Path, kernel: Path, jobs: int = 1, *, platform_guarded: bool = False) -> dict:
  if platform.system() != "Linux" or platform.machine() != "x86_64" or Path("/AGNOS").exists():
    raise BenchError("the power-cut bench is for off-device Linux x86 only")
  if jobs < 1:
    raise BenchError("guest job count must be positive")
  checkouts, tools, kernel = checkouts.resolve(), tools.resolve(), kernel.resolve()
  candidates = [candidate for candidate in REVISIONS if candidate != BASELINE]
  cases = [(candidate, cut, BASELINE, False, False) for candidate in candidates for cut in CUTS]
  cases += [(candidate, "receipt", prior, False, False) for prior in candidates for candidate in REVISIONS if candidate != prior]
  cases += [(candidate, "receipt", BASELINE, True, False) for candidate in candidates]
  cases += [(candidate, "receipt", BASELINE, again, True) for candidate in candidates for again in (False, True)]
  with TemporaryDirectory(prefix="rp75-guest-powercut-") as directory:
    scratch = Path(directory)
    initramfs, bundles = _initramfs(scratch, tools, checkouts, platform_guarded=platform_guarded)
    golden = scratch / "golden.ext4"
    with golden.open("xb") as stream:
      stream.truncate(64 * 1024 * 1024)
    subprocess.run(["mkfs.ext4", "-F", "-q", "-m", "0", "-E", "lazy_itable_init=0,lazy_journal_init=0", str(golden)], check=True, env=ENV)
    _guest(tools, kernel, initramfs, golden, "initialize", "ody-test", "confirmed", BASELINE, platform_guarded=platform_guarded)
    def run_case(case: tuple) -> dict:
      candidate, cut, prior, cut_recovery, pressure = case
      with TemporaryDirectory(prefix="case-", dir=scratch) as test_directory:
        crashed, replay = (Path(test_directory) / name for name in ("crashed.ext4", "replay.ext4"))
        shutil.copyfile(golden, crashed)
        _guest(tools, kernel, initramfs, crashed, "cut", candidate, cut, prior, pressure=pressure, platform_guarded=platform_guarded)
        cut_hash = _sha(crashed)
        if cut_recovery:
          recovery_disk = Path(test_directory) / "recovery-cut.ext4"
          shutil.copyfile(crashed, recovery_disk)
          _guest(tools, kernel, initramfs, recovery_disk, "cut-recovery", candidate, cut, prior, pressure=pressure,
                 platform_guarded=platform_guarded)
        else:
          recovery_disk = crashed
        shutil.copyfile(recovery_disk, replay)
        verification = "verify-recovery" if cut_recovery else "verify"
        result = _guest(tools, kernel, initramfs, replay, verification, candidate, cut, prior, pressure=pressure,
                        platform_guarded=platform_guarded)
        check = subprocess.run(["e2fsck", "-fn", str(replay)], env=ENV, capture_output=True, text=True, check=False)
        if check.returncode:
          raise BenchError(f"ext4 consistency check was unsuccessful\n{check.stdout}\n{check.stderr}")
        print(f"verified {candidate} {cut} from {prior}, cut during recovery={cut_recovery}, low space={pressure}", file=sys.stderr, flush=True)
        return {"candidate": candidate, "phase": cut, "prior": prior, "cut_during_recovery": cut_recovery,
                "initial_cut_image_sha256": cut_hash, "replayed_cut_image_sha256": _sha(recovery_disk),
                "filesystem_check_clean": True, **result}

    with ThreadPoolExecutor(max_workers=jobs) as executor:
      results = list(executor.map(run_case, cases))
  scope = "abrupt x86 QEMU guest loss, native Params and fixed-path settings, sampled sealed apps, and real ext4 journal replay"
  if platform_guarded:
    scope += " with a required boot-bound synthetic platform observation"
  return {"scope": scope, "cache": "none", "kernel_sha256": _sha(kernel), "bundles": bundles, "cases": results}


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("checkouts", type=Path)
  parser.add_argument("tools", type=Path, help="isolated Ubuntu QEMU/BusyBox tool tree")
  parser.add_argument("kernel", type=Path, help="known local x86 Linux kernel with built-in IDE and ext4")
  parser.add_argument("--jobs", type=int, default=1, help="number of independent scratch guests to test concurrently")
  parser.add_argument("--platform-guarded", action="store_true", help="require fresh platform evidence after each guest power cut")
  args = parser.parse_args()
  try:
    print(json.dumps(run(args.checkouts, args.tools, args.kernel, args.jobs, platform_guarded=args.platform_guarded), indent=2, sort_keys=True))
  except (BenchError, InventoryError, OSError, subprocess.SubprocessError, AssertionError) as exc:
    parser.exit(1, f"RP-75 power-cut bench failed: {exc}\n")


if __name__ == "__main__":
  main()
