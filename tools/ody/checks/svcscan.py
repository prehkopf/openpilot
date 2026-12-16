import ast
import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(sys.argv[1]) / 'openpilot'
spec = importlib.util.spec_from_file_location('ody_services', ROOT / 'cereal' / 'services.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
SERVICE_LIST = mod.SERVICE_LIST
SKIP = ('/tests/', '/test/', 'third_party', '/debug/', '/tools/')


def single_assignments(tree):
  """name -> value node, for names the file assigns exactly once (anywhere). Names assigned more than once map to None."""
  found = {}
  for n in ast.walk(tree):
    if isinstance(n, ast.Assign):
      targets, value = [t for t in n.targets if isinstance(t, ast.Name)], n.value
    elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
      targets, value = [n.target], n.value
    elif isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name):
      targets, value = [n.target], None
    else:
      continue
    for t in targets:
      found[t.id] = None if (t.id in found or value is None) else value
  return found


def service_names(node, assigned, seen=()):
  """Constant strings in a list/tuple literal, a '+' chain of them, or a bare Name assigned one. Anything else is skipped."""
  if isinstance(node, (ast.List, ast.Tuple)):
    return [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
  if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
    return service_names(node.left, assigned, seen) + service_names(node.right, assigned, seen)
  if isinstance(node, ast.IfExp):
    return service_names(node.body, assigned, seen) + service_names(node.orelse, assigned, seen)
  if isinstance(node, ast.Name) and node.id not in seen and assigned.get(node.id) is not None:
    return service_names(assigned[node.id], assigned, (*seen, node.id))
  return []


def const_str(node):
  return [node.value] if isinstance(node, ast.Constant) and isinstance(node.value, str) else []


def receiver_is(node, name):
  return (isinstance(node, ast.Name) and node.id == name) or (isinstance(node, ast.Attribute) and node.attr == name)


def used_names(n, assigned):
  """Service names used by one AST node (empty when the node isn't a service use or can't be resolved)."""
  if isinstance(n, ast.Subscript):
    return const_str(n.slice) if receiver_is(n.value, 'sm') else []
  if not isinstance(n, ast.Call) or not n.args:
    return []
  name = getattr(n.func, 'attr', getattr(n.func, 'id', ''))
  if name in ('SubMaster', 'PubMaster'):
    return service_names(n.args[0], assigned)
  if name in ('sub_sock', 'pub_sock', 'new_message'):
    return const_str(n.args[0])
  if name == 'send' and isinstance(n.func, ast.Attribute) and receiver_is(n.func.value, 'pm'):
    return const_str(n.args[0])
  return []


bad = []
for f in ROOT.rglob('*.py'):
  if any(s in f.as_posix() for s in SKIP):
    continue
  try:
    tree = ast.parse(f.read_bytes())
  except (SyntaxError, ValueError):
    continue
  assigned = single_assignments(tree)
  for n in ast.walk(tree):
    bad.extend(f"{f.relative_to(ROOT)}:{n.lineno} {s}" for s in used_names(n, assigned) if s not in SERVICE_LIST)
print(f"{len(SERVICE_LIST)} services; unknown names used: {len(bad)}")
print("\n".join(bad))
sys.exit(1 if bad else 0)
