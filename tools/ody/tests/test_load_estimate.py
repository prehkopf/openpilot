import os
import sys
import unittest
from types import SimpleNamespace
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "drive_report"))
sys.path.insert(0, os.path.join(HERE, ".."))

_had_opendbc = "opendbc.car.honda.carcontroller" in sys.modules
import fit_plant
import load_estimate
from load_estimate import C_GAS_EMPTY, MIN_SAMPLES, estimate, format_line, nearest_preset, preset_from_init

_leaked = not _had_opendbc and "opendbc.car.honda.carcontroller" in sys.modules

try:
  from opendbc.car.honda.carcontroller import ODYSSEY_LOAD_FACTORS
except Exception:
  ODYSSEY_LOAD_FACTORS = None

FACTORS = (1.0, 1.12, 1.25)


def synth(n=3000, dt=0.01, delay=0.5, coef=(0.00111, 0.183, -0.000345, 0.88), noise=0.01, seed=0):
  c_gas, c0, c_v2, b = coef
  rng = np.random.default_rng(seed)
  t = np.arange(n) * dt
  gas = rng.uniform(100, 1600, n)
  v = rng.uniform(5, 30, n)
  pitch = rng.normal(0, 0.03, n)
  act = np.ones(n)
  gp = np.zeros(n)
  bp = np.zeros(n)
  aego = rng.normal(0, 0.1, n)
  k = round(delay / dt)
  aego[k:] = c_gas * gas[:-k] + c0 + c_v2 * v[:-k] ** 2 - b * 9.81 * np.sin(pitch[:-k]) + rng.normal(0, noise, n - k)
  return np.column_stack([t, gas, aego, v, pitch, act, gp, bp])


class TestLoadEstimate(unittest.TestCase):
  def test_fit_recovers_plant(self):
    coef, rmse, n = fit_plant.fit(synth(), 0.01, 0.5)
    self.assertLess(abs(coef[0] - 0.00111) / 0.00111, 0.01)
    self.assertLess(abs(coef[3] - 0.88), 0.05)
    self.assertLess(abs(coef[1] - 0.183), 0.02)
    self.assertLess(abs(coef[2] + 0.000345), 2e-5)
    self.assertGreater(n, 2500)
    self.assertLess(rmse, 0.02)

  def test_fit_picks_half_second_delay(self):
    d = synth()
    delays = np.arange(0.2, 1.21, 0.1)
    rmses = [fit_plant.fit(d, 0.01, x)[1] for x in delays]
    self.assertAlmostEqual(float(delays[int(np.argmin(rmses))]), 0.5, places=6)

  def _check_mapping(self, factors):
    for i, f in enumerate(factors):
      self.assertEqual(nearest_preset(C_GAS_EMPTY / f, factors), i)
      est = estimate(synth(n=6000, coef=(C_GAS_EMPTY / f, 0.183, -0.000345, 0.88)), factors)
      self.assertEqual(est["nearest"], i)

  def test_scaled_c_gas_maps_back_to_preset(self):
    self._check_mapping(FACTORS)

  @unittest.skipUnless(ODYSSEY_LOAD_FACTORS is not None, "opendbc not importable")
  def test_real_factors_map_back_to_preset(self):
    self._check_mapping(ODYSSEY_LOAD_FACTORS)

  def test_too_few_samples_no_suggestion(self):
    est = estimate(synth(n=1000), FACTORS)
    self.assertLess(est["n"], MIN_SAMPLES)
    self.assertIsNone(est["nearest"])
    self.assertIn("under 3000 samples", format_line("r", 0, est))
    self.assertEqual(estimate(np.zeros((1, 8)), FACTORS)["n"], 0)

  def test_preset_from_fake_init(self):
    def init(entries):
      return SimpleNamespace(params=SimpleNamespace(entries=[SimpleNamespace(key=k, value=v) for k, v in entries]))
    self.assertEqual(preset_from_init(init([("DongleId", b"x"), ("OdysseyLoadPreset", b"2")])), 2)
    self.assertIsNone(preset_from_init(init([("DongleId", b"x")])))
    self.assertIsNone(preset_from_init(init([("OdysseyLoadPreset", b"abc")])))

  def test_format_line(self):
    est = estimate(synth(n=6000), FACTORS)
    line = format_line("route", 1, est)
    for s in ("preset 1 (family)", "samples", "rmse", "c_gas", "b ", "nearest"):
      self.assertIn(s, line)
    self.assertIn("preset ?", format_line("route", None, est))

  def test_import_has_no_side_effects(self):
    self.assertTrue(callable(load_estimate.main))
    self.assertTrue(callable(fit_plant.main))
    self.assertTrue(callable(fit_plant.load))
    self.assertTrue(callable(fit_plant.fit))
    if not _had_opendbc:
      self.assertFalse(_leaked)


if __name__ == "__main__":
  unittest.main()
