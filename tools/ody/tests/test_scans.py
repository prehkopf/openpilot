import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
CHECKS = REPO / "tools/ody/checks"

APP = """from openpilot.common.helpers import known_func
from openpilot.cereal import log


def run(name):
  sm = SubMaster(['carState', 'can'])
  s1 = messaging.sub_sock('can', timeout=20)
  s2 = messaging.pub_sock('logMessage')
  s3 = messaging.sub_sock(name)
  v = Params().get("IsMetric")
  known_func()
  return sm, s1, s2, s3, v, log
"""


def run(scan, root):
  return subprocess.run([sys.executable, "-I", str(CHECKS / scan), str(root)], capture_output=True, text=True, timeout=120)


def write(root, rel, text):
  p = Path(root) / rel
  p.parent.mkdir(parents=True, exist_ok=True)
  p.write_text(text, encoding="utf-8")


def make_tree(root):
  for rel in ("openpilot/__init__.py", "openpilot/common/__init__.py", "openpilot/cereal/__init__.py", "openpilot/selfdrive/__init__.py"):
    write(root, rel, "")
  write(root, "openpilot/common/params_keys.h", '{"IsMetric", {PERSISTENT, BOOL}},\n{"CarParams", {CLEAR_ON_MANAGER_START, BYTES}},\n')
  write(root, "openpilot/common/helpers.py", "def known_func():\n  return 1\n")
  write(root, "openpilot/cereal/services.py", 'SERVICE_LIST = {"can": None, "carState": None, "logMessage": None}\n')
  write(root, "openpilot/selfdrive/app.py", APP)


def test_clean_tree_passes(tmp_path):
  make_tree(tmp_path)
  for scan, text in (("importscan.py", "0 problems"), ("paramscan.py", "0 unregistered"), ("svcscan.py", "unknown names used: 0")):
    p = run(scan, tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr
    assert text in p.stdout, p.stdout + p.stderr


def test_capnp_false_positive_passes(tmp_path):
  make_tree(tmp_path)
  p = run("importscan.py", tmp_path)
  assert p.returncode == 0, p.stdout + p.stderr
  assert "import log" not in p.stdout, p.stdout + p.stderr


def test_missing_module_flagged(tmp_path):
  make_tree(tmp_path)
  write(tmp_path, "openpilot/selfdrive/bad.py", "import openpilot.nosuchmod\n")
  p = run("importscan.py", tmp_path)
  assert p.returncode == 1, p.stdout + p.stderr
  assert "import openpilot.nosuchmod: module missing" in p.stdout, p.stdout + p.stderr
  assert "1 problems" in p.stdout, p.stdout + p.stderr


def test_missing_name_flagged(tmp_path):
  make_tree(tmp_path)
  write(tmp_path, "openpilot/selfdrive/bad.py", "from openpilot.common.helpers import no_such_name\n")
  p = run("importscan.py", tmp_path)
  assert p.returncode == 1, p.stdout + p.stderr
  assert "from openpilot.common.helpers import no_such_name: name missing" in p.stdout, p.stdout + p.stderr


def test_unregistered_param_flagged(tmp_path):
  make_tree(tmp_path)
  write(tmp_path, "openpilot/selfdrive/bad.py", 'def f(Params):\n  return Params().get("NotRegisteredKey")\n')
  p = run("paramscan.py", tmp_path)
  assert p.returncode == 1, p.stdout + p.stderr
  assert "UNREGISTERED NotRegisteredKey" in p.stdout, p.stdout + p.stderr
  assert "1 unregistered" in p.stdout, p.stdout + p.stderr
  assert not any("IsMetric" in line for line in p.stdout.splitlines() if "UNREGISTERED" in line), p.stdout + p.stderr


def _svc_bad(tmp_path, text, expect):
  make_tree(tmp_path)
  write(tmp_path, "openpilot/selfdrive/bad.py", text)
  p = run("svcscan.py", tmp_path)
  assert p.returncode == 1, p.stdout + p.stderr
  assert any(line.endswith(expect) for line in p.stdout.splitlines()), p.stdout + p.stderr
  return p


def test_unknown_service_in_submaster_flagged(tmp_path):
  p = _svc_bad(tmp_path, "SubMaster(['carState', 'noSuchService'])\n", "bad.py:1 noSuchService")
  assert "unknown names used: 1" in p.stdout, p.stdout + p.stderr


def test_unknown_service_in_plus_list_flagged(tmp_path):
  p = _svc_bad(tmp_path, "SubMaster(['carState'] + ['noSuchPlus'])\n", "bad.py:1 noSuchPlus")
  assert "unknown names used: 1" in p.stdout, p.stdout + p.stderr


def test_unknown_service_in_plus_chain_with_variable_flagged(tmp_path):
  _svc_bad(tmp_path, "PubMaster(['can'] + ['carState'] + self.ext + ('noSuchChain',))\n", "bad.py:1 noSuchChain")


def test_unknown_service_in_multiline_plus_list_flagged(tmp_path):
  text = "self.sm = messaging.SubMaster(['can',\n  'carState'] + ['logMessage', 'noSuchMulti'],\n  poll='carState')\n"
  _svc_bad(tmp_path, text, "bad.py:1 noSuchMulti")


def test_unknown_service_in_conditional_part_flagged(tmp_path):
  _svc_bad(tmp_path, "PubMaster(['can'] + (['noSuchCond'] if FLAG else []))\n", "bad.py:1 noSuchCond")


def test_unknown_service_in_variable_list_flagged(tmp_path):
  _svc_bad(tmp_path, "def f():\n  pub_socks = ['can'] + ['noSuchVar']\n  return PubMaster(pub_socks)\n", "bad.py:3 noSuchVar")


def test_unknown_service_in_module_level_variable_flagged(tmp_path):
  _svc_bad(tmp_path, "SERVICES = ('carState', 'noSuchModuleVar')\n\n\ndef f():\n  return SubMaster(SERVICES)\n", "bad.py:5 noSuchModuleVar")


def test_unresolvable_service_lists_skipped(tmp_path):
  make_tree(tmp_path)
  text = "\n".join([
    "def f(ext, other):",
    "  a = ['noSuchA']",
    "  a = ['can']",  # assigned twice: ambiguous, skipped
    "  b = ['noSuchB']",
    "  b += ['can']",  # augmented: ambiguous, skipped
    "  return SubMaster(ext), SubMaster(a), SubMaster(b), SubMaster(['can'] + ext), PubMaster(other.services), SubMaster(make())",
    "",
  ])
  write(tmp_path, "openpilot/selfdrive/ok.py", text)
  p = run("svcscan.py", tmp_path)
  assert p.returncode == 0, p.stdout + p.stderr
  assert "unknown names used: 0" in p.stdout, p.stdout + p.stderr


def test_dynamic_names_in_other_scopes_skipped(tmp_path):
  make_tree(tmp_path)
  text = "\n".join([
    "module_services = ['shadowed']",
    "def first():",
    "  services = ['notUsedHere']",
    "def second(services):",
    "  return SubMaster(services)",
    "def third():",
    "  for services in make():",
    "    PubMaster(services)",
    "def fourth(module_services):",
    "  def inner():",
    "    return SubMaster(module_services)",
    "",
  ])
  write(tmp_path, "openpilot/selfdrive/ok.py", text)
  p = run("svcscan.py", tmp_path)
  assert p.returncode == 0, p.stdout + p.stderr


def test_same_name_in_distinct_scopes_checked(tmp_path):
  text = "\n".join([
    "def first():",
    "  services = ['can']",
    "  return SubMaster(services)",
    "",
    "def second():",
    "  services = ['badLocal']",
    "  return PubMaster(services)",
    "",
  ])
  _svc_bad(tmp_path, text, "bad.py:7 badLocal")


def test_known_services_in_new_forms_pass(tmp_path):
  make_tree(tmp_path)
  text = "\n".join([
    "def f(pm, sm):",
    "  s = ['can'] + ['carState']",
    "  m = messaging.new_message('carState')",
    "  pm.send('logMessage', m)",
    "  return SubMaster(s), sm['can'], self.sm['carState'], x.sm['can']",
    "",
  ])
  write(tmp_path, "openpilot/selfdrive/ok.py", text)
  p = run("svcscan.py", tmp_path)
  assert p.returncode == 0, p.stdout + p.stderr
  assert "unknown names used: 0" in p.stdout, p.stdout + p.stderr


def test_unknown_service_in_new_message_flagged(tmp_path):
  _svc_bad(tmp_path, "msg = messaging.new_message('noSuchNewMessage', 3)\n", "bad.py:1 noSuchNewMessage")


def test_unknown_service_in_pm_send_flagged(tmp_path):
  _svc_bad(tmp_path, "def f(pm):\n  pm.send('noSuchSend', msg)\n", "bad.py:2 noSuchSend")


def test_unknown_service_in_self_pm_send_flagged(tmp_path):
  _svc_bad(tmp_path, "class A:\n  def f(self):\n    self.pm.send('noSuchSelfSend', msg)\n", "bad.py:3 noSuchSelfSend")


def test_send_on_other_receiver_ignored(tmp_path):
  make_tree(tmp_path)
  write(tmp_path, "openpilot/selfdrive/ok.py", "def f(sock):\n  sock.send('not a service')\n")
  p = run("svcscan.py", tmp_path)
  assert p.returncode == 0, p.stdout + p.stderr


def test_unknown_service_in_sm_subscript_flagged(tmp_path):
  _svc_bad(tmp_path, "def f(sm):\n  return sm['noSuchSubscript']\n", "bad.py:2 noSuchSubscript")


def test_unknown_service_in_self_sm_subscript_flagged(tmp_path):
  _svc_bad(tmp_path, "class A:\n  def f(self):\n    return self.sm['noSuchSelfSm']['x']\n", "bad.py:3 noSuchSelfSm")


def test_unknown_service_in_other_object_sm_subscript_flagged(tmp_path):
  _svc_bad(tmp_path, "def f(x):\n  return x.sm['noSuchOtherSm']\n", "bad.py:2 noSuchOtherSm")


def test_subscripts_on_other_names_ignored(tmp_path):
  make_tree(tmp_path)
  write(tmp_path, "openpilot/selfdrive/ok.py", "def f(d, sm, key):\n  return d['whatever'], sm[key], sm[0]\n")
  p = run("svcscan.py", tmp_path)
  assert p.returncode == 0, p.stdout + p.stderr


def test_unknown_service_in_sub_sock_flagged(tmp_path):
  _svc_bad(tmp_path, "messaging.sub_sock('badSubService', timeout=20)\n", "bad.py:1 badSubService")


def test_unknown_service_in_pub_sock_flagged(tmp_path):
  _svc_bad(tmp_path, "pub_sock('badPubService')\n", "bad.py:1 badPubService")


def test_skip_dirs_ignored(tmp_path):
  make_tree(tmp_path)
  write(tmp_path, "openpilot/selfdrive/tests/test_x.py", 'messaging.sub_sock(\'badSubService\')\nParams().get("NotRegisteredKey")\n')
  for scan in ("svcscan.py", "paramscan.py"):
    p = run(scan, tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr
