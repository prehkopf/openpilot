import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import numpy as np


def make_extract(cc_late_s=0.0, drop_cc_t=None, ctl_drop_t=None):
  T = np.arange(3000) * 0.01
  ts = [float(t) for t in T]
  acmd = 0.5 * np.sin(2 * np.pi * T / 4)
  aego = 0.5 * np.sin(2 * np.pi * (T - 0.5) / 4) + 0.1
  des = np.sin(2 * np.pi * T / 7)
  act = des + 0.05
  cs = [[ts[i], 20.0, float(aego[i]), False, False, False, 0.0, 0.0, 100.0, True, True, False, False, False, False, "drive", 0]
        for i in range(len(ts))]
  cc = [[ts[i], True, True, True, float(acmd[i]), 0.2, "pid", 0.01] for i in range(len(ts))]
  co = [[ts[i], float(acmd[i]), 0.2, 1000, 0.0, 0.0] for i in range(len(ts))]
  ctl = [[ts[i], False, float(act[i]), float(des[i]), 0.0, 0.0, 0.0, "pid"] for i in range(len(ts))]
  cc = [r for r in cc if r[0] >= cc_late_s]
  if drop_cc_t is not None:
    del cc[int(np.argmin([abs(r[0] - drop_cc_t) for r in cc]))]
  if ctl_drop_t is not None:
    del ctl[int(np.argmin([abs(r[0] - ctl_drop_t) for r in ctl]))]
  return {
    "cs": cs, "cc": cc, "co": co, "ctl": ctl,
    "rad": [[0.0, False, 0, 0, 0, False]],
    "lp": [[0.0, "cruise", 0, False, True, True, False]],
    "tq": [[0.0, True, 1.0, 0.1, 0.0, 100, 10]],
    "ps": [[0.0, True, 0, 0, "none", "hondaBosch", 259, True]],
  }


HERE = Path(__file__).resolve()
TRACKING = HERE.parents[1] / "drive_report" / "tracking.py"
GOLDEN = HERE.parent / "data" / "tracking_aligned.txt"
PREPUSH = HERE.parents[1] / "prepush.sh"

_spec = importlib.util.spec_from_file_location("tracking", TRACKING)
tracking = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tracking)


def rt(d):
  return json.loads(json.dumps(d))


def late_short():
  return rt(make_extract(cc_late_s=0.3, drop_cc_t=15.0, ctl_drop_t=12.0))


def write_extract(tmp_path, d):
  path = tmp_path / "extract.json"
  path.write_text(json.dumps(d))
  return path


def run_cli(path):
  return subprocess.run([sys.executable, str(TRACKING), str(path)], capture_output=True, text=True, check=True)


def test_aligned_output_unchanged(tmp_path):
  path = write_extract(tmp_path, make_extract())
  assert run_cli(path).stdout.splitlines() == GOLDEN.read_text().splitlines()


def test_long_tracking_known_error():
  lt = tracking.long_tracking(tracking.load_streams(rt(make_extract())))
  assert abs(lt["mean"] - 0.10) < 0.01
  assert abs(lt["rms"] - 0.10) < 0.01


def test_late_cc_and_short_ctl():
  base = tracking.long_tracking(tracking.load_streams(rt(make_extract())))
  lt = tracking.long_tracking(tracking.load_streams(late_short()))
  assert abs(lt["mean"] - 0.10) < 0.01
  assert abs(lt["rms"] - 0.10) < 0.01
  assert abs(lt["mean"] - base["mean"]) < 0.005
  assert abs(lt["rms"] - base["rms"]) < 0.005


def test_lateral_band_err():
  bands = tracking.lateral_bands(tracking.load_streams(late_short()))
  b = [x for x in bands if (x["lo"], x["hi"]) == (35, 45)]
  assert b
  assert abs(b[0]["err_rms"] - 0.05) < 0.002


def test_resample_nearest_and_gap():
  out, ok = tracking.resample([0.0, 1.0], np.array([5.0, 7.0]), np.array([0.2, 0.7, 3.0]))
  assert list(out) == [5.0, 7.0, 7.0]
  assert list(ok) == [False, False, False]
  out, ok = tracking.resample([], np.array([], dtype=bool), np.array([0.0, 1.0]))
  assert not ok.any() and out.dtype == bool


def test_report_runs_on_late_short_extract(tmp_path):
  res = run_cli(write_extract(tmp_path, late_short()))
  assert "aEgo@+0.5s - cmd" in res.stdout
  assert "== lateral (latActive, no steer override) ==" in res.stdout
  assert "panda: rxInvalid max" in res.stdout


def test_prepush_runs_ody_tests():
  lines = PREPUSH.read_text().splitlines()
  assert any(ln.startswith("step ") and "pytest" in ln and "tools/ody/tests" in ln for ln in lines)


if __name__ == "__main__":
  with open(sys.argv[1], "w") as f:
    json.dump(make_extract(), f)
