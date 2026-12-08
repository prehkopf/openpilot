# ruff: noqa
import ast, sys, pathlib
import importlib.util
ROOT = pathlib.Path(sys.argv[1]) / 'openpilot'
spec = importlib.util.spec_from_file_location('ody_services', ROOT / 'cereal' / 'services.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
SERVICE_LIST = mod.SERVICE_LIST
SKIP = ('/tests/', '/test/', 'third_party', '/debug/', '/tools/')
bad = []
for f in ROOT.rglob('*.py'):
  if any(s in f.as_posix() for s in SKIP): continue
  try: tree = ast.parse(f.read_bytes())
  except (SyntaxError, ValueError): continue
  for n in ast.walk(tree):
    if not isinstance(n, ast.Call): continue
    name = getattr(n.func, 'attr', getattr(n.func, 'id', ''))
    if name in ('SubMaster', 'PubMaster') and n.args:
      a = n.args[0]
      if isinstance(a, (ast.List, ast.Tuple)):
        for e in a.elts:
          if isinstance(e, ast.Constant) and isinstance(e.value, str) and e.value not in SERVICE_LIST:
            bad.append(f"{f.relative_to(ROOT)}:{n.lineno} {e.value}")
    elif name in ('sub_sock', 'pub_sock') and n.args:
      a = n.args[0]
      if isinstance(a, ast.Constant) and isinstance(a.value, str) and a.value not in SERVICE_LIST:
        bad.append(f"{f.relative_to(ROOT)}:{n.lineno} {a.value}")
print(f"{len(SERVICE_LIST)} services; unknown names used: {len(bad)}")
print("\n".join(bad))
sys.exit(1 if bad else 0)
