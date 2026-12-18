import pathlib
import subprocess
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "checks"))
import cereal_audit as ca  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[3]


def st(body):
  return "struct S @0x1 { " + body + " }"


def cmp(old, new):
  return ca.compare({"t.capnp": old}, {"t.capnp": new})


class TestCompare(unittest.TestCase):
  def test_renumber(self):
    fails, warns = cmp(st("a @3 :Bool; b @4 :Int32;"), st("b @3 :Int32; a @4 :Bool;"))
    self.assertEqual(len(fails), 2)
    self.assertIn("t.capnp:S @3 was a :Bool, now b :Int32", fails)
    self.assertEqual(warns, [])

  def test_type_change(self):
    fails, _ = cmp(st("a @0 :UInt32;"), st("a @0 :Bool;"))
    self.assertEqual(fails, ["t.capnp:S @0 was a :UInt32, now a :Bool"])

  def test_rename(self):
    fails, _ = cmp(st("a @0 :Bool;"), st("b @0 :Bool;"))
    self.assertEqual(len(fails), 1)

  def test_deprecated_rename(self):
    self.assertEqual(cmp(st("a @0 :Bool;"), st("aDEPRECATED @0 :Bool;")), ([], []))

  def test_deprecated_type(self):
    self.assertEqual(cmp(st("a @0 :X;"), st("aDEPRECATED @0 :Deprecated.X;")), ([], []))

  def test_enum(self):
    fails, _ = cmp(st("enum E { x @0; y @1; }"), st("enum E { x @0; z @1; }"))
    self.assertEqual(fails, ["t.capnp:S.E @1 was y, now z"])

  def test_removed_ordinal(self):
    fails, warns = cmp(st("a @0 :Bool; b @1 :Bool;"), st("a @0 :Bool;"))
    self.assertEqual(fails, [])
    self.assertEqual(warns, ["t.capnp:S @1 removed (was b :Bool)"])

  def test_removed_struct(self):
    fails, warns = cmp(st("a @0 :Bool;") + " struct T @0x2 { c @0 :Bool; }", st("a @0 :Bool;"))
    self.assertEqual(fails, [])
    self.assertEqual(warns, ["t.capnp:T removed (1 ordinals)"])

  def test_removed_file(self):
    self.assertEqual(ca.compare({"t.capnp": st("a @0 :Bool;")}, {}), ([], ["t.capnp removed"]))

  def test_additions(self):
    old = st("a @0 :Bool;")
    new = st("a @0 :Bool; b @1 :Bool;") + " struct T @0x2 { c @0 :Bool; }"
    self.assertEqual(ca.compare({"t.capnp": old}, {"t.capnp": new, "u.capnp": new}), ([], []))

  def test_nested_scopes(self):
    src = "struct A { x @0 :Bool; struct B { y @0 :Bool; } }"
    self.assertEqual(ca.parse_schema(src), {"A": {0: ("x", "Bool")}, "A.B": {0: ("y", "Bool")}})
    fails, _ = cmp(src, "struct A { x @0 :Bool; struct B { y @0 :Int32; } }")
    self.assertEqual(fails, ["t.capnp:A.B @0 was y :Bool, now y :Int32"])


class TestParse(unittest.TestCase):
  def test_group_union(self):
    src = "struct A { g :group { x @0 :Bool; } u :union { y @1 :Bool; } union { z @2 :Bool; } }"
    self.assertEqual(ca.parse_schema(src), {"A.g": {0: ("x", "Bool")}, "A.u": {1: ("y", "Bool")}, "A": {2: ("z", "Bool")}})

  def test_comments(self):
    src = "# @0x1; { ;\nstruct A { # x @9 :Bool; {\n  a @0 :Bool; # }\n}"
    self.assertEqual(ca.parse_schema(src), {"A": {0: ("a", "Bool")}})

  def test_generic(self):
    self.assertIn("Map", ca.parse_schema("struct Map(Key, Value) @0xabc { e @0 :Key; }"))

  def test_default_and_colon(self):
    got = ca.parse_schema("struct A { a @0 :Int32 = -1; p @13: Float32; l @1 :List(List(Float32)); }")
    self.assertEqual(got, {"A": {0: ("a", "Int32"), 13: ("p", "Float32"), 1: ("l", "List(List(Float32))")}})

  def test_real_files(self):
    custom = ca.parse_schema((ROOT / "openpilot/cereal/custom.capnp").read_text(encoding="utf-8"))
    log = ca.parse_schema((ROOT / "openpilot/cereal/log.capnp").read_text(encoding="utf-8"))
    self.assertEqual(custom["SelfdriveStateSP"][4], ("wheelBookmarkCount", "UInt32"))
    dec = "LongitudinalPlanSP.DynamicExperimentalControl"
    self.assertEqual(custom[dec][3], ("reason", "DecReason"))
    self.assertEqual(custom[dec + ".DecReason"][5][0], "collision")
    self.assertEqual(log["ControlsState.lateralControlState"][53], ("pidState", "LateralPIDState"))
    self.assertEqual(log["SensorEventData"][13], ("proximity", "Float32"))
    self.assertEqual(log["InitData.deprecated"][1], ("gctx", "Text"))


class TestCli(unittest.TestCase):
  def test_head_vs_head(self):
    r = subprocess.run([sys.executable, str(ROOT / "tools/ody/checks/cereal_audit.py"), str(ROOT), "HEAD"], capture_output=True, text=True)
    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
    self.assertIn("0 failures", r.stdout)


class TestWiring(unittest.TestCase):
  def test_wiring(self):
    prepush = (ROOT / "tools/ody/prepush.sh").read_text(encoding="utf-8")
    self.assertIn("cereal_audit.py", prepush)
    self.assertIn("$LOG/cereal_audit.log", prepush)
    readme = (ROOT / "tools/ody/README.md").read_text(encoding="utf-8")
    self.assertIn("**cereal_audit:**", readme)
    self.assertIn("Covered by `release_audit` (params) and `cereal_audit` (cereal)", readme)
    self.assertNotIn("capnp", (ROOT / "tools/ody/checks/release_audit.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
  unittest.main()
