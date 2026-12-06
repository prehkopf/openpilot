import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "drive_report"))
import uphill  # noqa: E402

SCRIPT = Path(__file__).resolve().parents[1] / "drive_report" / "uphill.py"


def mk(req=lambda t: 0.1, aego=lambda t: -0.1, pitch_deg=1.8, v=20.0, hole=None, T=20.0):
  ts = [float(t) for t in np.round(np.arange(0, T, 0.01), 6)]
  cs = [[t, v, float(aego(t)), False, False] for t in ts]
  cc = [[t, True, True, True, float(req(t)), 0.0, 'pid', float(np.radians(pitch_deg))]
        for t in ts if not (hole and hole[0] < t < hole[1])]
  co = [[t, float(req(t)), 0.0, 0, 1500.0, 0.0] for t in ts]
  return dict(cs=cs, cc=cc, co=co)


def capture(rows):
  buf = io.StringIO()
  with contextlib.redirect_stdout(buf):
    uphill.report(rows)
  return buf.getvalue()


class TestUphill(unittest.TestCase):
  def test_shortfall_band(self):
    rows = uphill.rows_from_extract(mk())
    self.assertTrue(rows)
    for r in rows:
      self.assertLess(abs((r[2] - r[3]) - 0.2), 1e-9)
    out = capture(rows)
    lines = [ln for ln in out.splitlines() if ln.split() and ln.split()[0] == '+1.5..+2.0']
    self.assertEqual(len(lines), 1)
    self.assertLess(abs(float(lines[0].split()[4]) - 0.2), 0.01)

  def test_hole_compares_by_time(self):
    rows = uphill.rows_from_extract(mk(req=lambda t: 0.2 + 0.05 * t, hole=(10.0, 10.3)))
    for r in rows:
      self.assertLess(abs(r[2] - (0.2 + 0.05 * (r[0] - 0.5))), 1e-3)
    self.assertFalse(any(10.0 < r[0] < 10.8 - 1e-6 for r in rows))
    self.assertTrue(any(r[0] >= 10.8 - 1e-6 for r in rows))
    self.assertTrue(any(r[0] < 10.0 for r in rows))

  def test_nothing_qualifies(self):
    self.assertEqual(uphill.rows_from_extract(mk(v=5.0)), [])
    self.assertEqual(uphill.rows_from_extract(dict(cs=[], cc=[], co=[])), [])
    self.assertEqual(capture([]).strip(), 'no steady samples')

  def test_cli_no_samples(self):
    with tempfile.TemporaryDirectory() as d:
      p = Path(d) / "ext.json"
      p.write_text(json.dumps(mk(v=5.0)))
      r = subprocess.run([sys.executable, str(SCRIPT), str(p)], capture_output=True, text=True)
    self.assertEqual(r.returncode, 0, r.stderr)
    self.assertIn('no steady samples', r.stdout)

  def test_import_has_no_side_effects(self):
    for name in ('main', 'report', 'rows_from_extract'):
      self.assertTrue(hasattr(uphill, name))


if __name__ == "__main__":
  unittest.main()
