"""cereal_audit.py: a cereal field that changes name or type at the same ordinal fails; removals warn; additions pass."""
import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "ody" / "checks"))
import cereal_audit as ca


def audit(old, new):
  return ca.compare({"t.capnp": old}, {"t.capnp": new})


class TestCompare(unittest.TestCase):
  def test_renumbered_field_fails(self):
    fails, warns = audit("struct S { a @3 :Bool; b @4 :Int32; }", "struct S { b @3 :Int32; a @4 :Bool; }")
    self.assertEqual(len(fails), 2)
    self.assertEqual(warns, [])
    self.assertEqual(fails[0], "t.capnp:S @3 was a :Bool, now b :Int32")

  def test_type_change_fails(self):
    fails, _ = audit("struct S { a @4 :UInt32; }", "struct S { a @4 :Bool; }")
    self.assertEqual(fails, ["t.capnp:S @4 was a :UInt32, now a :Bool"])

  def test_plain_rename_fails(self):
    fails, _ = audit("struct S { a @1 :Bool; }", "struct S { b @1 :Bool; }")
    self.assertEqual(len(fails), 1)

  def test_deprecated_rename_passes(self):
    self.assertEqual(audit("struct S { a @1 :Bool; }", "struct S { aDEPRECATED @1 :Bool; }"), ([], []))

  def test_deprecated_type_move_passes(self):
    self.assertEqual(audit("struct S { a @1 :X; }", "struct S { aDEPRECATED @1 :Deprecated.X; }"), ([], []))

  def test_deprecated_type_without_rename_passes(self):
    self.assertEqual(audit("struct S { a @1 :X; }", "struct S { a @1 :Deprecated.X; }"), ([], []))

  def test_enumerant_rename_fails(self):
    fails, _ = audit("struct S { enum E { x @0; y @1; } }", "struct S { enum E { x @0; z @1; } }")
    self.assertEqual(fails, ["t.capnp:S.E @1 was y, now z"])

  def test_removed_ordinal_warns(self):
    fails, warns = audit("struct S { a @0 :Bool; b @1 :Bool; }", "struct S { a @0 :Bool; }")
    self.assertEqual(fails, [])
    self.assertEqual(warns, ["t.capnp:S @1 removed (was b :Bool)"])

  def test_removed_struct_warns_once(self):
    fails, warns = audit("struct S { a @0 :Bool; } struct T { x @0 :Bool; y @1 :Bool; }", "struct S { a @0 :Bool; }")
    self.assertEqual(fails, [])
    self.assertEqual(warns, ["t.capnp:T removed (2 ordinals)"])

  def test_removed_file_warns_once(self):
    fails, warns = ca.compare({"t.capnp": "struct S { a @0 :Bool; b @1 :Bool; }"}, {})
    self.assertEqual(fails, [])
    self.assertEqual(warns, ["t.capnp removed"])

  def test_additions_pass(self):
    old = "struct S { a @0 :Bool; }"
    new = "struct S { a @0 :Bool; b @1 :Bool; } struct N { c @0 :Bool; }"
    self.assertEqual(ca.compare({"t.capnp": old}, {"t.capnp": new, "u.capnp": "struct U { d @0 :Bool; }"}), ([], []))

  def test_nested_scope_change_reported_with_full_scope(self):
    old = "struct A { x @0 :Bool; struct B { y @0 :Bool; } }"
    new = "struct A { x @0 :Bool; struct B { y @0 :Int32; } }"
    fails, _ = audit(old, new)
    self.assertEqual(fails, ["t.capnp:A.B @0 was y :Bool, now y :Int32"])


def audit_full(old, new):
  return ca.compare_full({"t.capnp": old}, {"t.capnp": new})


class TestReservedSlots(unittest.TestCase):
  def test_claiming_a_reserved_struct_slot_is_info(self):
    old = "struct Event { union { customReserved10 @136 :Custom.CustomReserved10; } }"
    new = "struct Event { union { passAdvice @136 :Custom.PassAdvice; } }"
    fails, warns, infos = audit_full(old, new)
    self.assertEqual((fails, warns), ([], []))
    self.assertEqual(infos, ["t.capnp:Event @136 claimed reserved slot (was customReserved10 :Custom.CustomReserved10, now passAdvice :Custom.PassAdvice)"])
    self.assertEqual(audit(old, new), ([], []))

  def test_claiming_an_uppercase_reserved_name_is_info(self):
    fails, warns, infos = audit_full("struct S { xRESERVED1 @4 :Bool; }", "struct S { speed @4 :Float32; }")
    self.assertEqual((fails, warns, len(infos)), ([], [], 1))

  def test_reserved_slot_with_void_type_can_be_claimed(self):
    self.assertEqual(audit_full("struct S { reserved3 @3 :Void; }", "struct S { a @3 :Text; }")[0], [])

  def test_reserved_name_on_a_real_struct_still_fails(self):
    fails, _, infos = audit_full("struct S { reservedFoo @3 :Real.Thing; }", "struct S { a @3 :Other; }")
    self.assertEqual(len(fails), 1)
    self.assertEqual(infos, [])

  def test_non_reserved_retype_still_fails(self):
    fails, _, infos = audit_full("struct S { a @3 :Bool; }", "struct S { b @3 :Bool; }")
    self.assertEqual((len(fails), infos), (1, []))

  def test_replacing_a_real_field_with_a_reserved_one_fails(self):
    fails, _, _ = audit_full("struct S { passAdvice @3 :Custom.PassAdvice; }", "struct S { customReserved3 @3 :Custom.CustomReserved3; }")
    self.assertEqual(len(fails), 1)


class TestTypeSpelling(unittest.TestCase):
  def test_qualified_and_unqualified_are_equal(self):
    self.assertEqual(audit("struct S { a @1 :Car.CarState; }", "struct S { a @1 :CarState; }"), ([], []))
    self.assertEqual(audit("struct S { a @1 :CarState; }", "struct S { a @1 :Car.CarState; }"), ([], []))

  def test_qualifier_inside_list_is_ignored(self):
    self.assertEqual(audit("struct S { a @1 :List(Car.CarState); }", "struct S { a @1 :List(CarState); }"), ([], []))

  def test_different_type_name_fails(self):
    fails, _ = audit("struct S { a @1 :Car.CarState; }", "struct S { a @1 :Car.CarParams; }")
    self.assertEqual(len(fails), 1)

  def test_different_qualifier_fails(self):
    fails, _ = audit("struct S { a @1 :Car.CarState; }", "struct S { a @1 :Other.CarState; }")
    self.assertEqual(len(fails), 1)

  def test_list_versus_plain_fails(self):
    fails, _ = audit("struct S { a @1 :CarState; }", "struct S { a @1 :List(CarState); }")
    self.assertEqual(len(fails), 1)

  def test_struct_type_rename_at_same_ordinal_still_fails(self):
    fails, _ = audit("struct S { a @1 :OldName; }", "struct S { a @1 :NewName; }")
    self.assertEqual(fails, ["t.capnp:S @1 was a :OldName, now a :NewName"])


class TestGroupMoves(unittest.TestCase):
  OLD = "struct A { x @0 :Bool; g :group { y @1 :Int32; } }"

  def test_move_out_of_group_with_type_change_fails(self):
    fails, warns = audit(self.OLD, "struct A { x @0 :Bool; y @1 :Float32; }")
    self.assertEqual(fails, ["t.capnp:A.g @1 was y :Int32, now y :Float32 (moved to A)"])
    self.assertEqual(warns, [])

  def test_move_into_group_with_type_change_fails(self):
    fails, _ = audit("struct A { x @0 :Bool; y @1 :Int32; }", "struct A { x @0 :Bool; g :group { y @1 :Float32; } }")
    self.assertEqual(fails, ["t.capnp:A @1 was y :Int32, now y :Float32 (moved to A.g)"])

  def test_pure_move_out_of_group_passes(self):
    self.assertEqual(audit(self.OLD, "struct A { x @0 :Bool; y @1 :Int32; }"), ([], []))

  def test_pure_move_into_named_union_passes(self):
    old = "struct A { x @0 :Bool; y @1 :Int32; }"
    self.assertEqual(audit(old, "struct A { x @0 :Bool; u :union { y @1 :Int32; z @2 :Bool; } }"), ([], []))

  def test_move_between_groups_with_type_change_fails(self):
    old = "struct A { g :group { y @1 :Int32; } }"
    fails, _ = audit(old, "struct A { h :group { y @1 :Bool; } }")
    self.assertEqual(len(fails), 1)

  def test_group_removed_with_ordinal_gone_still_warns(self):
    fails, warns = audit(self.OLD, "struct A { x @0 :Bool; }")
    self.assertEqual(fails, [])
    self.assertEqual(warns, ["t.capnp:A.g removed (1 ordinals)"])

  def test_nested_struct_ordinals_do_not_mix_with_parent(self):
    old = "struct A { x @0 :Bool; struct B { y @0 :Bool; } }"
    self.assertEqual(audit(old, old), ([], []))


class TestStringLiterals(unittest.TestCase):
  def test_hash_inside_string_is_not_a_comment(self):
    text = 'struct A { x @0 :Bool; const c :Text = "a#b"; y @1 :Int32; }'
    self.assertEqual(ca.parse_schema(text), {"A": {0: ("x", "Bool"), 1: ("y", "Int32")}})

  def test_brace_and_semicolon_inside_string_are_ignored(self):
    text = 'struct A { x @0 :Bool; const c :Text = "};{ z @9 :Bool;"; y @1 :Int32; }'
    self.assertEqual(ca.parse_schema(text), {"A": {0: ("x", "Bool"), 1: ("y", "Int32")}})

  def test_comment_after_string_still_stripped(self):
    text = 'struct A { x @0 :Bool; # "unterminated @5 :Bool;\n y @1 :Int32; }'
    self.assertEqual(ca.parse_schema(text), {"A": {0: ("x", "Bool"), 1: ("y", "Int32")}})


class TestParse(unittest.TestCase):
  def test_nested_structs_are_separate_scopes(self):
    got = ca.parse_schema("struct A { x @0 :Bool; struct B { y @0 :Bool; } }")
    self.assertEqual(got, {"A": {0: ("x", "Bool")}, "A.B": {0: ("y", "Bool")}})

  def test_named_group_and_union_add_a_segment(self):
    got = ca.parse_schema("struct A { g :group { x @0 :Bool; } u :union { y @1 :Bool; z @2 :Bool; } }")
    self.assertEqual(got, {"A.g": {0: ("x", "Bool")}, "A.u": {1: ("y", "Bool"), 2: ("z", "Bool")}})

  def test_anonymous_union_belongs_to_parent(self):
    got = ca.parse_schema("struct A { w @0 :Bool; union { y @1 :Bool; z @2 :Bool; } }")
    self.assertEqual(got, {"A": {0: ("w", "Bool"), 1: ("y", "Bool"), 2: ("z", "Bool")}})

  def test_comments_are_ignored(self):
    text = "# header @0x1; { ;\nstruct A { # note @7 :Bool; {\n  x @0 :Bool; # trailing @9 :Int32;\n}\n}"
    self.assertEqual(ca.parse_schema(text), {"A": {0: ("x", "Bool")}})

  def test_file_level_statements_ignored(self):
    text = "\n".join([
      "@0xf3b1f17e25a4285b;",
      'using Cxx = import "./include/c++.capnp";',
      '$Cxx.namespace("cereal");',
      "const logVersion :Int32 = 1;",
      "struct A { x @0 :Bool; }",
    ])
    self.assertEqual(ca.parse_schema(text), {"A": {0: ("x", "Bool")}})

  def test_generic_struct_name_and_id(self):
    got = ca.parse_schema("struct Map(Key, Value) @0xabc {\n  entries @0 :List(Entry);\n}")
    self.assertEqual(got, {"Map": {0: ("entries", "List(Entry)")}})

  def test_default_is_not_part_of_type(self):
    self.assertEqual(ca.parse_schema("struct A { x @0 :Int32 = -1; }"), {"A": {0: ("x", "Int32")}})

  def test_no_space_before_colon_and_nested_list(self):
    got = ca.parse_schema("struct A { p @13: Float32; q @14 :List(List( Float32 )); }")
    self.assertEqual(got, {"A": {13: ("p", "Float32"), 14: ("q", "List(List(Float32))")}})

  def test_enum_with_id(self):
    got = ca.parse_schema("struct A { enum E @0x1234 { a @0; b @1; } }")
    self.assertEqual(got, {"A.E": {0: ("a", ""), 1: ("b", "")}})


class TestRealSchemas(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    cereal = ROOT / "openpilot" / "cereal"
    cls.custom = ca.parse_schema((cereal / "custom.capnp").read_text())
    cls.log = ca.parse_schema((cereal / "log.capnp").read_text())

  def test_fork_fields(self):
    self.assertEqual(self.custom["SelfdriveStateSP"][4], ("wheelBookmarkCount", "UInt32"))
    self.assertEqual(self.custom["LongitudinalPlanSP.DynamicExperimentalControl"][3], ("reason", "DecReason"))
    self.assertEqual(self.custom["LongitudinalPlanSP.DynamicExperimentalControl.DecReason"][5][0], "collision")

  def test_upstream_anchors(self):
    self.assertEqual(self.log["ControlsState.lateralControlState"][53], ("pidState", "LateralPIDState"))
    self.assertEqual(self.log["SensorEventData"][13], ("proximity", "Float32"))
    self.assertEqual(self.log["InitData.deprecated"][1], ("gctx", "Text"))


class TestCli(unittest.TestCase):
  def test_head_against_head_is_clean(self):
    r = subprocess.run([sys.executable, str(ROOT / "tools/ody/checks/cereal_audit.py"), str(ROOT), "HEAD"], capture_output=True, text=True)
    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
    self.assertIn("0 failures", r.stdout)


class TestWiring(unittest.TestCase):
  def test_prepush_runs_it(self):
    src = (ROOT / "tools/ody/prepush.sh").read_text()
    self.assertIn("cereal_audit.py", src)
    self.assertIn("$LOG/cereal_audit.log", src)

  def test_readme_documents_it(self):
    src = (ROOT / "tools/ody/README.md").read_text()
    self.assertIn("**cereal_audit:**", src)
    self.assertIn("Covered by `release_audit` (params) and `cereal_audit` (cereal)", src)

  def test_release_audit_untouched_by_cereal(self):
    self.assertNotIn("capnp", (ROOT / "tools/ody/checks/release_audit.py").read_text())


if __name__ == "__main__":
  unittest.main()
