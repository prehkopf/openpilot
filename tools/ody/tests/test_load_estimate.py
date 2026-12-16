import contextlib
import io
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

ODY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ODY))
sys.path.insert(0, str(ODY / "drive_report"))
import fit_plant
import load_estimate

# the plant from tools/ody/README.md section 5 (the empty-van fit, routes 7 and 8)
C_GAS, C0, C_V2, B = 0.00111361, 0.182683, -0.000344564, 0.880315
FACTORS = (1.0, 1.15, 1.25)  # ODYSSEY_LOAD_FACTORS; tests that need a particular set pass it in
DT = 0.01


def plant_rows(n=6000, c_gas=C_GAS, b=B, delay_s=0.5, noise=0.0, seed=1):
  """Rows as fit_plant.load() returns them, from made-up gas, speed and pitch through the README plant."""
  t = np.arange(n) * DT
  gas = 800 + 300 * np.sin(2 * np.pi * t / 7) + 200 * np.sin(2 * np.pi * t / 3.1) + 100 * np.sin(2 * np.pi * t / 1.3)
  v = 22 + 5 * np.sin(2 * np.pi * t / 11) + 2 * np.sin(2 * np.pi * t / 4.3)
  pitch = 0.03 * np.sin(2 * np.pi * t / 13) + 0.01 * np.sin(2 * np.pi * t / 5.7)
  k = int(round(delay_s / DT))
  aego = np.zeros(n)
  aego[k:] = (c_gas * gas + C0 + C_V2 * v ** 2 - b * fit_plant.G * np.sin(pitch))[:n - k]
  if noise:
    aego += np.random.default_rng(seed).normal(0, noise, n)
  one, zero = np.ones(n), np.zeros(n)
  return np.column_stack([t, gas, aego, v, pitch, one, zero, zero])


class TestFit(unittest.TestCase):
  def test_recovers_known_coefficients(self):
    coef, rmse, n = fit_plant.fit(plant_rows(), DT, 0.5)
    np.testing.assert_allclose(coef, [C_GAS, C0, C_V2, B], rtol=1e-4)
    self.assertLess(rmse, 1e-6)
    self.assertGreater(n, 5000)

  def test_recovers_coefficients_with_noise(self):
    coef, rmse, _ = fit_plant.fit(plant_rows(n=12000, noise=0.1), DT, 0.5)
    self.assertLess(abs(coef[0] - C_GAS) / C_GAS, 0.02)
    self.assertLess(abs(coef[3] - B), 0.1)
    self.assertLess(abs(rmse - 0.1), 0.01)

  def test_best_delay_is_the_true_delay(self):
    for true_delay in (0.3, 0.5, 0.8):
      d = plant_rows(delay_s=true_delay)
      delays = np.arange(0.2, 1.21, 0.1)
      errs = [fit_plant.fit(d, DT, x)[1] for x in delays]
      self.assertAlmostEqual(delays[int(np.argmin(errs))], true_delay, places=6)

  def test_pedal_and_inactive_samples_are_left_out(self):
    d = plant_rows()
    d[:2000, 6] = 1  # gas pressed
    d[2000:2500, 5] = 0  # long not active
    d[2500:3000, 7] = 1  # brake pressed
    d[:3000, 2] += 50.0  # poison the response in the left-out block: it must not reach the fit
    coef, _, n = fit_plant.fit(d, DT, 0.5)
    self.assertLess(n, len(d) - 3000)
    np.testing.assert_allclose(coef, [C_GAS, C0, C_V2, B], rtol=1e-4)


class TestParsePreset(unittest.TestCase):
  def entries(self, **kv):
    return [SimpleNamespace(key=k, value=v) for k, v in kv.items()]

  def test_reads_preset(self):
    e = self.entries(IsMetric=b"1", OdysseyLoadPreset=b"2", Other=b"x")
    self.assertEqual(load_estimate.parse_preset(e), 2)
    self.assertEqual(load_estimate.parse_preset(self.entries(OdysseyLoadPreset=b"0\n")), 0)

  def test_missing_or_garbage_is_none(self):
    self.assertIsNone(load_estimate.parse_preset([]))
    self.assertIsNone(load_estimate.parse_preset(self.entries(IsMetric=b"1")))
    self.assertIsNone(load_estimate.parse_preset(self.entries(OdysseyLoadPreset=b"")))
    self.assertIsNone(load_estimate.parse_preset(self.entries(OdysseyLoadPreset=b"family")))
    self.assertIsNone(load_estimate.parse_preset(self.entries(OdysseyLoadPreset=b"\xff\xfe")))

  def test_accepts_pairs(self):
    self.assertEqual(load_estimate.parse_preset([("OdysseyLoadPreset", b"1")]), 1)
    self.assertEqual(load_estimate.parse_preset([(b"OdysseyLoadPreset", b"1")]), 1)


class TestNearestPreset(unittest.TestCase):
  def test_each_preset_maps_back_to_itself(self):
    for i, f in enumerate(FACTORS):
      self.assertEqual(load_estimate.nearest_preset(load_estimate.EMPTY_C_GAS / f, FACTORS), i)

  def test_between_presets_picks_the_closer(self):
    self.assertEqual(load_estimate.nearest_preset(load_estimate.EMPTY_C_GAS / 1.06, FACTORS), 0)
    self.assertEqual(load_estimate.nearest_preset(load_estimate.EMPTY_C_GAS / 1.09, FACTORS), 1)
    self.assertEqual(load_estimate.nearest_preset(load_estimate.EMPTY_C_GAS / 1.21, FACTORS), 2)
    self.assertEqual(load_estimate.nearest_preset(load_estimate.EMPTY_C_GAS / 1.6, FACTORS), 2)
    self.assertEqual(load_estimate.nearest_preset(load_estimate.EMPTY_C_GAS * 1.2, FACTORS), 0)

  def test_unusable_c_gas_has_no_preset(self):
    for c in (0.0, -0.001, float("nan"), float("inf")):
      self.assertIsNone(load_estimate.nearest_preset(c, FACTORS))

  def test_real_factors_are_sane(self):
    try:
      factors = load_estimate.load_factors()
    except RuntimeError as e:
      self.skipTest(str(e))
    self.assertEqual(factors[0], 1.0)
    self.assertEqual(list(factors), sorted(factors))
    for i, f in enumerate(factors):
      self.assertEqual(load_estimate.nearest_preset(load_estimate.EMPTY_C_GAS / f, factors), i)


class TestEstimate(unittest.TestCase):
  def test_loaded_drive_maps_to_its_preset(self):
    for i, f in enumerate(FACTORS):
      est = load_estimate.estimate(plant_rows(c_gas=load_estimate.EMPTY_C_GAS / f), FACTORS)
      self.assertEqual(est["nearest"], i)
      self.assertAlmostEqual(est["c_gas"], load_estimate.EMPTY_C_GAS / f, delta=1e-6)
      self.assertAlmostEqual(est["rel"], 1 / f, delta=2e-3)
      self.assertAlmostEqual(est["implied"], f, delta=2e-3)
      self.assertAlmostEqual(est["b"], B, delta=1e-3)
      self.assertGreaterEqual(est["n"], load_estimate.MIN_SAMPLES)

  def test_too_few_samples_gives_no_suggestion(self):
    d = plant_rows(n=1000)
    est = load_estimate.estimate(d, FACTORS)
    self.assertLess(est["n"], load_estimate.MIN_SAMPLES)
    self.assertGreater(est["n"], 0)
    self.assertIsNone(est["nearest"])
    line = load_estimate.format_line("rlogs/r1", 1, est, FACTORS)
    self.assertIn("no suggestion", line)
    self.assertNotIn("nearest preset", line)
    # the same data does give one when the minimum is lowered
    self.assertIsNotNone(load_estimate.estimate(d, FACTORS, min_samples=100)["nearest"])

  def test_minimum_is_inclusive(self):
    n = load_estimate.estimate(plant_rows(), FACTORS)["n"]
    self.assertIsNotNone(load_estimate.estimate(plant_rows(), FACTORS, min_samples=n)["nearest"])
    self.assertIsNone(load_estimate.estimate(plant_rows(), FACTORS, min_samples=n + 1)["nearest"])

  def test_empty_and_degenerate_input(self):
    for d in (np.array([]), np.zeros((1, 8)), np.zeros((0, 8)), np.zeros((50, 8))):
      est = load_estimate.estimate(d, FACTORS)
      self.assertIsNone(est["nearest"])
      self.assertEqual(est["n"], 0)
      self.assertIn("no suggestion", load_estimate.format_line("r", None, est, FACTORS))

  def test_van_that_accelerates_more_than_empty_does_not_break(self):
    est = load_estimate.estimate(plant_rows(c_gas=load_estimate.EMPTY_C_GAS * 1.3), FACTORS)
    self.assertEqual(est["nearest"], 0)  # lighter than empty: closest preset is still the empty van


class TestFormat(unittest.TestCase):
  def test_line_has_every_field(self):
    est = load_estimate.estimate(plant_rows(c_gas=load_estimate.EMPTY_C_GAS / 1.15), FACTORS)
    line = load_estimate.format_line("/rlogs/00000008--83edc4fea4", 2, est, FACTORS)
    self.assertTrue(line.startswith("00000008--83edc4fea4: preset 2 | n="))
    for part in ("rmse", "c_gas", "x empty", "implied load 1.15", "b 0.88", "nearest preset 1 (factor 1.15)", "differs from logged"):
      self.assertIn(part, line)
    self.assertNotIn("\n", line)

  def test_matching_preset_has_no_warning_and_unknown_preset_prints_question_mark(self):
    est = load_estimate.estimate(plant_rows(), FACTORS)
    self.assertNotIn("differs", load_estimate.format_line("r", 0, est, FACTORS))
    line = load_estimate.format_line("r", None, est, FACTORS)
    self.assertIn("preset ?", line)
    self.assertNotIn("differs", line)


class TestMain(unittest.TestCase):
  def run_main(self, argv, rows, preset=1, files=("a/rlog.zst",)):
    buf = io.StringIO()
    with (mock.patch.object(load_estimate, "route_files", lambda prefix: list(files) if "empty-route" not in prefix else []),
          mock.patch.object(fit_plant, "load", lambda paths: rows),
          mock.patch.object(load_estimate, "read_preset", lambda f: preset),
          mock.patch.object(load_estimate, "load_factors", lambda: FACTORS),
          contextlib.redirect_stdout(buf)):
      load_estimate.main(argv)
    return buf.getvalue().splitlines()

  def test_one_line_per_route(self):
    rows = plant_rows(c_gas=load_estimate.EMPTY_C_GAS / 1.25)
    lines = self.run_main(["/r/0001--aaa", "/r/0002--bbb", "/r/empty-route"], rows, preset=2)
    self.assertEqual(len(lines), 3)
    self.assertIn("preset 2", lines[0])
    self.assertIn("nearest preset 2 (factor 1.25)", lines[0])
    self.assertNotIn("differs", lines[0])
    self.assertTrue(lines[1].startswith("0002--bbb:"))
    self.assertEqual(lines[2], "empty-route: no segments found")

  def test_min_samples_option(self):
    rows = plant_rows(n=1000)
    self.assertIn("no suggestion", self.run_main(["/r/x"], rows)[0])
    self.assertIn("nearest preset", self.run_main(["/r/x", "--min-samples", "100"], rows)[0])

  def test_no_routes_is_a_usage_error(self):
    with self.assertRaises(SystemExit):
      load_estimate.main([])


if __name__ == "__main__":
  unittest.main()
