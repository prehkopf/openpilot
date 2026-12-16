"""Pair native Params and the modem's fixed-path reader inside a disposable guest."""

import ast
import logging
import os
import runpy
import subprocess
import sys
from pathlib import Path
from types import ModuleType


PARAMS_ROOT = Path("/data/params")
TIMERS = {"ody-dev": 90, "ody-test": 120, "ody-next": 45}
TIMER = "MaxTimeOffroad"
NATIVE_LIBRARY = "openpilot/common/libparams_c.so"
PARAMS_WRAPPER = "openpilot/common/params.py"
MODEM = "openpilot/common/hardware/comma/modem.py"
BUSYBOX = "/bin/busybox"


class GuestSettings:
  def __init__(self):
    # The initramfs owns both the fixed mountpoint and the disposable guest disk.
    if (Path("/AGNOS").exists() or "rdinit=/init" not in Path("/proc/cmdline").read_text().split()
        or not Path("/rp75/sealed/bundles.json").is_file() or not Path("/state").is_mount()):
      raise RuntimeError("fixed-path settings are for the disposable RP-75 guest")
    self.root = Path("/state/settings")

  def require_closed(self) -> None:
    if PARAMS_ROOT.is_mount() or any(PARAMS_ROOT.iterdir()):
      raise RuntimeError("fixed-path settings are already exposed")

  def initialize(self, sealed: Path) -> None:
    self.root.mkdir(mode=0o700)
    for build, timer in TIMERS.items():
      (self.root / build).mkdir(mode=0o700)
      self.probe(sealed / build, build, expected=None, write=timer)
    self.snapshot(TIMERS)

  def probe(self, app: Path, build: str, *, expected: int | None, write: int | None = None) -> None:
    self.require_closed()
    source = self.root / build
    if not source.is_dir() or source.is_symlink():
      raise RuntimeError("invalid build settings store")
    subprocess.run([BUSYBOX, "mount", "--bind", str(source), str(PARAMS_ROOT)], check=True)
    try:
      if not PARAMS_ROOT.is_mount() or not PARAMS_ROOT.samefile(source):
        raise RuntimeError("the fixed path did not bind the selected store")
      env = dict(os.environ, PARAMS_ROOT=str(PARAMS_ROOT), OPENPILOT_PREFIX="d")
      subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve()), str(app),
                      "" if expected is None else str(expected), "" if write is None else str(write)],
                     env=env, check=True, timeout=15)
    finally:
      subprocess.run([BUSYBOX, "umount", str(PARAMS_ROOT)], check=True)
    self.require_closed()

  def snapshot(self, expected: dict[str, int]) -> dict[str, int]:
    self.require_closed()
    observed = {}
    for build, timer in expected.items():
      root = self.root / build
      target = Path(os.readlink(root / "d"))
      if target.parent != PARAMS_ROOT or (root / target.name).is_symlink():
        raise RuntimeError("native Params link escaped the build store")
      stored = int((root / target.name / TIMER).read_text())
      if stored != timer:
        raise RuntimeError(f"persisted settings mismatch for {build}: expected {timer}, found {stored}")
      observed[build] = stored
    return observed


def _fixed_reader(path: Path):
  tree = ast.parse(path.read_text(), filename=str(path))
  modem, = [node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Modem"]
  reader, = [node for node in modem.body if isinstance(node, ast.FunctionDef) and node.name == "_read_param"]
  reader.decorator_list = []
  namespace = {}
  exec(compile(ast.Module(body=[reader], type_ignores=[]), str(path), "exec"), namespace)
  return namespace["_read_param"]


def _probe(app: Path, expected: int | None, write: int | None) -> None:
  GuestSettings()
  if os.environ.get("PARAMS_ROOT") != str(PARAMS_ROOT) or os.environ.get("OPENPILOT_PREFIX") != "d" or not PARAMS_ROOT.is_mount():
    raise RuntimeError("native settings probe requires the guest fixed-path bind")
  # The exact Python wrapper loads its colocated C++ library. The logging
  # adapter avoids starting the application IPC stack in the initramfs.
  swaglog = ModuleType("openpilot.common.swaglog")
  swaglog.cloudlog = logging.getLogger("rp75-guest-params")
  sys.modules[swaglog.__name__] = swaglog
  native = runpy.run_path(str(app / PARAMS_WRAPPER))
  if Path(native["lib"]._name).resolve() != (app / NATIVE_LIBRARY).resolve():
    raise RuntimeError("wrong native Params library")
  params = native["Params"]()
  fixed = _fixed_reader(app / MODEM)
  if Path(params.get_param_path(TIMER)) != PARAMS_ROOT / "d" / TIMER:
    raise RuntimeError("native Params and the fixed reader have different paths")
  if params.get(TIMER) != expected or fixed(TIMER) != ("" if expected is None else str(expected)):
    raise RuntimeError("native Params or the fixed reader opened the wrong settings store")
  if write is not None:
    params.put(TIMER, write, block=True)
    if params.get(TIMER) != write or fixed(TIMER) != str(write):
      raise RuntimeError("fixed reader could not see the native settings write")


if __name__ == "__main__":
  app, expected, write = sys.argv[1:]
  _probe(Path(app), int(expected) if expected else None, int(write) if write else None)
