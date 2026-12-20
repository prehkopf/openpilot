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


SCOPES = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef,
          ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def enclosing_scope(node, parents):
  while not isinstance(node, SCOPES):
    node = parents[node]
  return node


def single_assignments(tree, parents):
  """Resolve assignments in their own scope; ambiguous or dynamic bindings map to None."""
  found = {}
  for n in ast.walk(tree):
    if isinstance(n, ast.Assign):
      targets, value = [t for t in n.targets if isinstance(t, ast.Name)], n.value
    elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
      targets, value = [n.target], n.value
    elif isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name):
      targets, value = [n.target], None
    elif isinstance(n, ast.arg):
      found.setdefault(enclosing_scope(n, parents), {})[n.arg] = None
      continue
    elif isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
      if isinstance(parents[n], (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        continue
      targets, value = [n], None
    else:
      continue
    for t in targets:
      scope = found.setdefault(enclosing_scope(n, parents), {})
      scope[t.id] = None if (t.id in scope or value is None) else value
  return found


def visible_assignments(scope, parents, assignments):
  if isinstance(scope, ast.Module):
    return assignments.get(scope, {})
  outer = enclosing_scope(parents[scope], parents)
  if isinstance(outer, ast.ClassDef) and isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
    outer = enclosing_scope(parents[outer], parents)
  return visible_assignments(outer, parents, assignments) | assignments.get(scope, {})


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
  parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
  assignments = single_assignments(tree, parents)
  visible = {scope: visible_assignments(scope, parents, assignments) for scope in ast.walk(tree) if isinstance(scope, SCOPES)}
  for n in ast.walk(tree):
    scope = enclosing_scope(n, parents)
    bad.extend(f"{f.relative_to(ROOT)}:{n.lineno} {s}" for s in used_names(n, visible[scope]) if s not in SERVICE_LIST)
print(f"{len(SERVICE_LIST)} services; unknown names used: {len(bad)}")
print("\n".join(bad))
sys.exit(1 if bad else 0)
