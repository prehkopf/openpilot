import ast
import importlib.util
import json
import pathlib
import re
import sys
import tempfile
import types

ROOT = pathlib.Path(__file__).resolve().parent.parent
HEADER = ROOT / "openpilot/common/params_keys.h"
PROFILE = ROOT / "settings_profile.json"
MODULE = ROOT / "openpilot/common/settings_profile.py"
TEST = ROOT / "openpilot/common/tests/test_settings_profile.py"
KEY_RE = re.compile(r'^\s*\{"(\w+)",\s*\{([^,}]+),\s*(STRING|BOOL|INT|FLOAT|TIME|JSON|BYTES)\b')
HEADER_LINES = [
  '{"SettingsProfileApplied", {PERSISTENT, STRING}},  // RehkopfPilot settings_profile.json version last applied',
  '{"WhatsNewSeenBuild", {PERSISTENT, STRING}},  // RehkopfPilot: codename whose what\'s-new card was last shown',
  '{"UpdaterTargetRemote", {PERSISTENT, STRING}},  // RehkopfPilot: fork URL picked in the branch switcher',
]
REHKOPF_COUNT = 5  # occurrences of "// RehkopfPilot" in the original header (3 on one line, 2 elsewhere)
FITS = {"BOOL": lambda v: isinstance(v, bool), "INT": lambda v: isinstance(v, int) and not isinstance(v, bool),
        "STRING": lambda v: isinstance(v, str), "JSON": lambda v: isinstance(v, (dict, list))}
OK_PUT = {(str, "STRING"), (bool, "BOOL"), (int, "INT"), (float, "FLOAT"), (dict, "JSON"), (list, "JSON")}


def load_module(logged, fails):
  root = types.ModuleType("openpilot")
  root.__path__ = []
  common = types.ModuleType("openpilot.common")
  common.__path__ = []
  basedir = types.ModuleType("openpilot.common.basedir")
  basedir.BASEDIR = str(ROOT)
  swaglog = types.ModuleType("openpilot.common.swaglog")

  class Cloudlog:
    def warning(self, msg):
      logged.append(msg)

  swaglog.cloudlog = Cloudlog()
  for name, mod in (("openpilot", root), ("openpilot.common", common), ("openpilot.common.basedir", basedir), ("openpilot.common.swaglog", swaglog)):
    sys.modules[name] = mod
  if "openpilot.common.params" in MODULE.read_text(encoding="utf-8"):
    fails.append("settings_profile.py mentions openpilot.common.params")
  spec = importlib.util.spec_from_file_location("sp_under_test", str(MODULE))
  mod = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(mod)
  return mod


def main():
  fails = []
  header_text = HEADER.read_text(encoding="utf-8")
  lines = header_text.splitlines()
  types_ = {}
  for line in lines:
    m = KEY_RE.match(line)
    if m:
      types_[m.group(1)] = m.group(3)

  stripped = [ln.strip() for ln in lines]
  for want in HEADER_LINES:
    if want.strip() not in stripped:
      fails.append(f"header line missing: {want}")
  if header_text.count("// RehkopfPilot") != REHKOPF_COUNT:
    fails.append(f"header has {header_text.count('// RehkopfPilot')} '// RehkopfPilot', expected {REHKOPF_COUNT}")
  for i, ln in enumerate(lines, 1):
    if ln.count("// RehkopfPilot") > 1:
      fails.append(f"header line {i} has more than one '// RehkopfPilot'")

  profile = json.loads(PROFILE.read_text(encoding="utf-8"))
  for key, value in profile["params"].items():
    t = types_.get(key)
    if t is None:
      fails.append(f"profile key {key} not in header")
    elif t not in FITS or not FITS[t](value):
      fails.append(f"profile value for {key} ({type(value).__name__}) doesn't fit {t}")

  logged = []
  try:
    sp = load_module(logged, fails)
  except Exception as e:  # noqa: BLE001
    fails.append(f"cannot load settings_profile.py: {type(e).__name__}")
    sp = None

  class FakeParams:
    def __init__(self):
      self.store = {}

    def all_keys(self):
      return [k.encode() for k in types_]

    def get(self, key):
      return self.store.get(key)

    def put(self, key, value, block=False):
      if (type(value), types_[key]) not in OK_PUT:
        raise TypeError(f"mismatch {key} value={value!r}")
      self.store[key] = value

    def put_bool(self, key, value, block=False):
      self.store[key] = value

  class BadMadsParams(FakeParams):
    def put(self, key, value, block=False):
      if key == "Mads":
        raise ValueError("bad")
      super().put(key, value, block)

  if sp is not None:
    with tempfile.TemporaryDirectory() as d:
      def prof(name, params, version=1):
        p = pathlib.Path(d) / name
        p.write_text(json.dumps({"version": version, "params": params}), encoding="utf-8")
        return str(p)

      try:
        fp = FakeParams()
        res = sp.apply_settings_profile(fp, path=prof("a.json", {"Mads": 12345, "LongitudinalPersonality": "SECRET-VALUE-37", "DisableUpdates": False}))
        if res != ["DisableUpdates"]:
          fails.append(f"(1) returned {res}")
        if fp.store.get("DisableUpdates", True) is not False or "Mads" in fp.store or "LongitudinalPersonality" in fp.store:
          fails.append(f"(1) bad store {sorted(fp.store)}")
        if fp.store.get("SettingsProfileApplied") != "1":
          fails.append("(1) applied key not set")
        if not any("Mads" in m for m in logged) or not any("LongitudinalPersonality" in m for m in logged):
          fails.append("(1) missing warnings naming the keys")
        if any("12345" in m or "SECRET-VALUE-37" in m for m in logged):
          fails.append("(1) a logged message leaks a value")

        res = sp.apply_settings_profile(FakeParams(), force=True, path=prof("b.json", {"LongitudinalPersonality": True, "Mads": True}))
        if res != ["Mads"]:
          fails.append(f"(2) returned {res}")

        res = sp.apply_settings_profile(BadMadsParams(), force=True, path=prof("c.json", {"Mads": True, "DisableUpdates": False}))
        if res != ["DisableUpdates"]:
          fails.append(f"(3) returned {res}")

        res = sp.apply_settings_profile(FakeParams(), force=True, path=prof("d.json", {"NoSuchKeyOnThisBuild": 1, "Mads": True}))
        if res != ["Mads"]:
          fails.append(f"(4) returned {res}")
      except Exception as e:  # noqa: BLE001
        fails.append(f"behaviour check raised {type(e).__name__}")

  try:
    tree = ast.parse(TEST.read_text(encoding="utf-8"))
  except (OSError, SyntaxError) as e:
    fails.append(f"cannot parse test file: {e}")
    tree = None
  if tree is not None:
    funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    for name in ("test_repo_profile_is_valid", "test_mistyped_entries_are_skipped"):
      if name not in funcs:
        fails.append(f"missing test {name}")
    f = funcs.get("test_repo_profile_is_valid")
    if f is not None and not any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "get_type" for n in ast.walk(f)):
      fails.append("test_repo_profile_is_valid doesn't call get_type")
    f = funcs.get("test_mistyped_entries_are_skipped")
    if f is not None:
      consts = {n.value for n in ast.walk(f) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
      for c in ("Mads", "LongitudinalPersonality", "x", "DisableUpdates"):
        if c not in consts:
          fails.append(f"test_mistyped_entries_are_skipped lacks constant {c!r}")
    if not any(isinstance(n, ast.ImportFrom) and n.module == "openpilot.common.params" and any(a.name == "ParamKeyType" for a in n.names)
               for n in ast.walk(tree)):
      fails.append("test file doesn't import ParamKeyType")

  if fails:
    for f in fails:
      print(f"FAIL: {f}")
    return 1
  print("ok")
  return 0


sys.exit(main())
