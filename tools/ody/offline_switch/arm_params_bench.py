"""Build and exercise native AArch64 Params under QEMU using pinned wheel inputs."""

import argparse
import hashlib
import json
import platform
import shutil
import subprocess
import tomllib
import zipfile
from importlib import metadata, util
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from arm_cpu_bench import CLEAN_ENV, _checked, _guest_summary, _run_guest
from arm_params_checks import RESULT_PREFIX
from run_source_bench import REVISIONS
from runtime_inventory import _native_metadata, _read_artifact
from settings_native import FIXTURES
from source_inventory import InventoryError, verify_checkout


PACKAGES = {f"comma-deps-{name}": name for name in ("capnproto", "json11", "zeromq")}
COMMON_SOURCES = ("params_c.cc", "params.cc", "swaglog.cc", "util.cc", "ratekeeper.cc", "yuv.cc")
PYTHON_FILES = ("openpilot/common/params.py", "openpilot/common/settings_profile.py", "openpilot/common/basedir.py",
                "openpilot/common/tests/test_params.py", "settings_profile.json")


def _dependencies(checkout: Path) -> dict:
  lock = tomllib.loads((checkout / "uv.lock").read_text())
  pins = {}
  for package in lock["package"]:
    if package["name"] in PACKAGES:
      wheel, = [item for item in package["wheels"] if item["url"].endswith("manylinux_2_28_aarch64.whl")]
      pins[package["name"]] = {"version": package["version"], **wheel}
  if pins.keys() != PACKAGES.keys():
    raise InventoryError("Params target wheel pins are incomplete")
  return pins


def _stage_libraries(pins: dict, wheels: Path, sdk: Path) -> dict:
  verified = {}
  for package, name in PACKAGES.items():
    pin = pins[package]
    wheel = wheels / PurePosixPath(pin["url"]).name
    with wheel.open("rb") as source:
      checksum = hashlib.file_digest(source, "sha256").hexdigest()
    if f"sha256:{checksum}" != pin["hash"] or wheel.stat().st_size != pin["size"]:
      raise InventoryError(f"locked AArch64 wheel did not match: {package}")
    verified[package] = {"wheel": wheel.name, "sha256": checksum}
    with zipfile.ZipFile(wheel) as archive:
      for member in archive.infolist():
        relative = PurePosixPath(member.filename.partition(".data/purelib/")[2])
        if relative.parts[:3] not in ((name, "install", "include"), (name, "install", "lib")) or member.is_dir():
          continue
        if ".." in relative.parts:
          raise InventoryError(f"invalid path in {package}")
        destination = sdk / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(member) as source, destination.open("xb") as target:
          shutil.copyfileobj(source, target)
  return verified


def _build_params(checkout: Path, build: Path, toolchain: Path, sdk: Path, capnproto: Path) -> dict:
  cereal = checkout / "openpilot/cereal"
  car = checkout / "opendbc_repo/opendbc/car"
  generated = build / "openpilot/cereal/gen/cpp"
  generated.mkdir(parents=True)
  capnp_env = dict(CLEAN_ENV, PATH=f"{capnproto / 'bin'}:{CLEAN_ENV['PATH']}")
  _checked([str(capnproto / "bin/capnpc"), f"--src-prefix={cereal}", f"--src-prefix={car}", f"--import-path={car}",
            f"--import-path={capnproto / 'include'}", *[str(cereal / name) for name in ("log.capnp", "deprecated.capnp", "custom.capnp")],
            str(car / "car.capnp"), "-o", f"c++:{generated}"], env=capnp_env)

  relative = "openpilot/common/libparams_c.so"
  target = build / relative
  target.parent.mkdir(parents=True, exist_ok=True)
  compiler = toolchain / "usr/bin/aarch64-linux-gnu-g++-13"
  binutils_env = dict(CLEAN_ENV, LD_LIBRARY_PATH=str(toolchain / "usr/lib/x86_64-linux-gnu"))
  _checked([str(compiler), f"--sysroot={toolchain}", "-std=c++17", "-mcpu=cortex-a57", "-O2", "-pthread", "-fPIC", "-shared",
            "-Wl,--as-needed,--no-undefined", f"-ffile-prefix-map={checkout}=openpilot-src", f"-ffile-prefix-map={build}=arm-params-build",
            *[f"-I{path}" for path in (build, generated, checkout, checkout / "openpilot", *[sdk / name / "install/include" for name in PACKAGES.values()])],
            *[str(checkout / "openpilot/common" / name) for name in COMMON_SOURCES],
            str(sdk / "zeromq/install/lib/libzmq.a"), str(sdk / "json11/install/lib/libjson11.a"), "-o", str(target)], env=binutils_env)
  _, artifact = _read_artifact(build, relative)
  artifact.update(_native_metadata(target, "aarch64"))
  if artifact["interpreter"] or artifact["search_paths"]:
    raise InventoryError("unexpected interpreter or search path in AArch64 libparams_c.so")
  return artifact


def run(root: Path, toolchain: Path, python_root: Path, wheels: Path) -> dict:
  if platform.system() != "Linux" or platform.machine() != "x86_64" or Path("/AGNOS").exists():
    raise InventoryError("the AArch64 Params bench requires an off-device Linux x86 host")
  toolchain, python_root, wheels = toolchain.resolve(), python_root.resolve(), wheels.resolve()
  check_script = Path(__file__).with_name("arm_params_checks.py")
  results = {}
  with TemporaryDirectory(prefix="rp75-arm-params-", dir=toolchain.parent) as scratch:
    sdk = Path(scratch) / "sdk"
    for name, revision in REVISIONS.items():
      checkout = root.resolve() / name
      verify_checkout(checkout, revision)
      pins = _dependencies(checkout)
      if not results:
        verified = _stage_libraries(pins, wheels, sdk)
        sdk_pins = pins
        compiler_version = metadata.version("comma-deps-capnproto")
        spec = util.find_spec("capnproto")
        if compiler_version != pins["comma-deps-capnproto"]["version"] or spec is None or spec.origin is None:
          raise InventoryError("host Cap'n Proto compiler does not match the locked version")
        capnproto = Path(spec.origin).parent / "install"
      elif pins != sdk_pins:
        raise InventoryError("the checked-out pins use different Params target dependencies")

      build = Path(scratch) / name
      artifact = _build_params(checkout, build, toolchain, sdk, capnproto)
      for relative in PYTHON_FILES:
        target = build / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(checkout / relative, target)
      version, default_timer, preferences = FIXTURES[name]
      guest_env = dict(CLEAN_ENV, PARAMS_ROOT=str(build / "preferences"), OPENPILOT_PREFIX="d")
      phases = {}
      for phase in ("initialize", "reopen"):
        args = [str(build), phase, version, str(default_timer), str(preferences["MaxTimeOffroad"])]
        output = _run_guest(build, toolchain, python_root, check_script, args, env=guest_env)
        phases[phase] = _guest_summary(output, RESULT_PREFIX)
      results[name] = {"revision": revision, "artifact": artifact, "guest_processes": phases}
  return {"scope": "AArch64 Params on Ubuntu userland with pinned C++ dependencies and synthetic settings", "wheels": verified, "builds": results}


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("root", type=Path, help="parent of the three exact hydrated worktrees")
  parser.add_argument("toolchain", type=Path, help="isolated Ubuntu ARM cross-toolchain tree with QEMU user mode")
  parser.add_argument("python_root", type=Path, help="isolated AArch64 CPython 3.12 runtime")
  parser.add_argument("wheels", type=Path, help="directory containing the three locked AArch64 comma-deps wheels")
  args = parser.parse_args()
  try:
    report = run(args.root, args.toolchain, args.python_root, args.wheels)
  except (InventoryError, OSError, subprocess.TimeoutExpired) as exc:
    parser.exit(1, f"AArch64 Params bench failed: {exc}\n")
  print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
  main()
