"""Gentle set-speed taps (RP-70, param OdyGentleSetSpeed): off changes nothing; on, a set speed a few mph above vEgo
raises the cruise acceleration by at most 0.55 m/s^2, back to the normal ceiling by a 10 mph gap. Braking, leads and
the Experimental (e2e) target are untouched."""
import itertools

import numpy as np

from openpilot.cereal import custom, messaging
from opendbc.car import structs
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib import longitudinal_planner as lp
from openpilot.selfdrive.controls.lib.highway_following import CATCHUP_EXTRA_ACCEL
from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner, get_cruise_accel, get_max_accel

CP = structs.CarParams()
CP.steerRatio = 14.4
CP.wheelbase = 3.0
CP.longitudinalActuatorDelay = 0.5  # the Odyssey's
MPH = CV.MPH_TO_MS
EPS = 1e-9


def settle(v_cruise, v_ego, gentle, e2e=False, extra=0.0, a0=0.0, steps=200, allow_throttle=True, angle=0.0):
  """a_cruise after the jerk limit has settled, with v_ego held (open loop)."""
  a = a0
  for _ in range(steps):
    a = get_cruise_accel(e2e, v_cruise, v_ego, a, angle, CP, DT_MDL, -0.3, allow_throttle, a, extra, gentle)
  return a


def test_design_values():
  # literals on purpose: a test that reads the constant can't catch a change to it
  assert lp.GENTLE_ACCEL == 0.55
  assert abs(lp.GENTLE_GAP_BP[0] - 2.2352) < 1e-4  # 5 mph
  assert abs(lp.GENTLE_GAP_BP[1] - 4.4704) < 1e-4  # 10 mph


def test_small_step_is_capped():
  # the 2026-12-12 tap: set speed 38 -> 44 mph at 41 mph asked for the full 0.98 m/s^2 ceiling
  v_ego = 41 * MPH
  off = settle(44 * MPH, v_ego, False)
  on = settle(44 * MPH, v_ego, True)
  assert abs(off - get_max_accel(v_ego)) < 1e-6 and off > 0.95
  assert abs(on - 0.55) < 1e-6
  for gap_mph in (2.0, 4.0, 5.0):  # anywhere up to 5 mph: the full cap (or less, when the gap itself is smaller)
    for v_mph in (35, 45, 55):
      on = settle((v_mph + gap_mph) * MPH, v_mph * MPH, True)
      assert on <= 0.55 + 1e-6
      assert abs(on - min(0.55, gap_mph * MPH)) < 1e-6


def test_large_step_is_unchanged():
  # beyond 10 mph above vEgo: exactly today's ceiling (at 10 mph itself it is reached up to float round-off)
  for v_mph, gap_mph in itertools.product((30, 41, 55, 70), (10.01, 15, 25)):
    v_ego, v_cruise = v_mph * MPH, (v_mph + gap_mph) * MPH
    assert settle(v_cruise, v_ego, True) == settle(v_cruise, v_ego, False)


def test_blend_between_5_and_10_mph_is_monotonic():
  v_ego = 45 * MPH
  vals = [settle(v_ego + g * MPH, v_ego, True) for g in np.linspace(5, 10, 11)]
  assert all(b >= a - EPS for a, b in zip(vals, vals[1:], strict=False))
  assert abs(vals[0] - 0.55) < 1e-6 and abs(vals[-1] - get_max_accel(v_ego)) < 1e-6
  assert 0.55 < vals[5] < get_max_accel(v_ego)


def test_never_raises_and_braking_is_identical():
  grid = itertools.product(np.linspace(0, 35, 15), np.linspace(-8, 8, 33), (0.0, 0.1, CATCHUP_EXTRA_ACCEL),
                           (-1.5, 0.0, 1.0), (True, False), (0.0, 20.0))
  for v_ego, gap, extra, a0, allow_throttle, angle in grid:
    v_cruise = max(0.0, v_ego + gap)
    args = (v_cruise, v_ego, a0, angle, CP, DT_MDL, -0.3, allow_throttle, a0, extra)
    off = get_cruise_accel(False, *args, False)
    on = get_cruise_accel(False, *args, True)
    assert on <= off + EPS
    if off <= 0.0 or v_cruise <= v_ego:
      assert on == off, (v_ego, gap, extra, a0)  # slowing down or holding: never touched


def test_e2e_is_identical():
  for v_ego, gap, a0 in itertools.product(np.linspace(0, 35, 8), np.linspace(-5, 5, 11), (-1.0, 0.0, 1.0)):
    args = (v_ego + gap, v_ego, a0, 0.0, CP, DT_MDL, -0.3, True, a0, 0.0)
    assert get_cruise_accel(True, *args, True) == get_cruise_accel(True, *args, False)


def test_full_catchup_keeps_todays_ceiling():
  # a lead well ahead that the catch-up is closing on wants the stronger ceiling: the cap fades out with it
  v_ego, v_cruise = 55 * MPH, 58 * MPH
  assert settle(v_cruise, v_ego, True, extra=CATCHUP_EXTRA_ACCEL) == settle(v_cruise, v_ego, False, extra=CATCHUP_EXTRA_ACCEL)
  half = settle(v_cruise, v_ego, True, extra=CATCHUP_EXTRA_ACCEL / 2)
  assert 0.55 < half < settle(v_cruise, v_ego, False, extra=CATCHUP_EXTRA_ACCEL / 2)


# --- the whole planner -------------------------------------------------------------------------------------------

class NoDec:
  def update(self, sm):
    pass

  def active(self):
    return False

  def mode(self):
    return 'acc'

  def enabled(self):
    return False

  def accel_cap(self):
    return float('inf')


class MockSubMaster(dict):
  def __init__(self, services):
    super().__init__(services)
    self.valid = dict.fromkeys(services, True)
    self.logMonoTime = dict.fromkeys(services, 0)
    self.updated = dict.fromkeys(services, True)
    self.recv_frame = dict.fromkeys(services, 1)

  def all_checks(self, service_list=None):
    return True


def build_sm(v_ego, set_mph, a_ego=0.0, experimental=False, lead=None, model_accel=0.3):
  services = {}
  for service in ("controlsState", "vehicleParameters", "carStateSP", "liveMapDataSP", "gpsLocationExternal", "gpsLocation"):
    services[service] = getattr(messaging.new_message(service), service)
  radar = messaging.new_message('radarState')
  if lead is not None:
    d_rel, v_lead, a_lead = lead
    lo = radar.radarState.leadOne
    lo.present, lo.dRel, lo.vLead, lo.vLeadK, lo.aLeadK, lo.aLeadTau, lo.modelProb = True, d_rel, v_lead, v_lead, a_lead, 1.5, 0.9
  services['radarState'] = radar.radarState.as_reader()
  cs = messaging.new_message('carState')
  cs.carState.vEgo, cs.carState.aEgo = float(v_ego), float(a_ego)
  cs.carState.vCruise = cs.carState.vCruiseCluster = float(set_mph * CV.MPH_TO_KPH)
  services['carState'] = cs.carState.as_reader()
  ss = messaging.new_message('selfdriveState')
  ss.selfdriveState.experimentalMode = experimental
  ss.selfdriveState.enabled = True
  ss.selfdriveState.personality = 'aggressive'
  services['selfdriveState'] = ss.selfdriveState.as_reader()
  cc = messaging.new_message('carControl')
  cc.carControl.enabled = True
  cc.carControl.longActive = True
  services['carControl'] = cc.carControl.as_reader()
  model = messaging.new_message('modelV2')
  model.modelV2.orientationRate.z = [0.01] * 33  # nonzero: a straight path divides by zero in SCC vision
  model.modelV2.velocity.x = [float(v_ego)] * 33
  model.modelV2.position.x = [float(i) for i in range(33)]
  model.modelV2.action.desiredAcceleration = model_accel
  model.modelV2.meta.disengagePredictions.gasPressProbs = [1.0] * 6
  services['modelV2'] = model.modelV2.as_reader()
  return MockSubMaster(services)


def drive(gentle, v0_mph, set_mph, secs=12.0, **kw):
  """Closed loop: the van follows aTarget after the Odyssey's 0.5 s lag. Returns (aTarget, vEgo) per step."""
  planner = LongitudinalPlanner(CP, custom.CarParamsSP.new_message().as_reader(), init_v=v0_mph * MPH)
  planner.dec = NoDec()
  planner.gentle_set_speed = gentle
  v, a, out = v0_mph * MPH, 0.0, []
  for _ in range(int(secs / DT_MDL)):
    planner.update(build_sm(v, set_mph, a, **kw))
    out.append((float(planner.output_a_target), v))
    a += (planner.output_a_target - a) * DT_MDL / 0.5
    v += a * DT_MDL
  return out


def test_planner_small_tap():
  # 41 -> 44 mph set speed, ACC: today peaks at the 0.98 ceiling; gentle stays at 0.55 and still gets there
  off, on = drive(False, 41, 44), drive(True, 41, 44)
  assert max(a for a, _ in off) > 0.9
  assert max(a for a, _ in on) <= 0.55 + 1e-6
  assert on[-1][1] > 43.5 * MPH  # within half a mph of the set speed after 12 s


def test_planner_large_step_same_peak():
  off, on = drive(False, 41, 60, secs=4.0), drive(True, 41, 60, secs=4.0)
  assert max(a for a, _ in on) == max(a for a, _ in off)


def test_planner_off_is_bit_identical_to_default():
  # a planner whose attribute was never set (today's) and one with the toggle off give the same output, step for step
  base = LongitudinalPlanner(CP, custom.CarParamsSP.new_message().as_reader(), init_v=41 * MPH)
  base.dec = NoDec()
  off = drive(False, 41, 44)
  v, a = 41 * MPH, 0.0
  for a_off, v_off in off:
    assert v == v_off
    base.update(build_sm(v, 44, a))
    assert float(base.output_a_target) == a_off
    a += (base.output_a_target - a) * DT_MDL / 0.5
    v += a * DT_MDL


def test_planner_lead_braking_identical():
  # a lead braking hard ahead: the lead plan wins either way, the toggle changes nothing
  kw = {"lead": (25.0, 12.0, -2.0)}
  off, on = drive(False, 41, 44, secs=3.0, **kw), drive(True, 41, 44, secs=3.0, **kw)
  assert off == on
  assert min(a for a, _ in on) < -0.5


def test_planner_experimental_target_identical():
  # e2e (Experimental without DEC): the model's own target is used as before
  kw = {"experimental": True, "model_accel": 0.9}
  assert drive(False, 41, 44, secs=3.0, **kw) == drive(True, 41, 44, secs=3.0, **kw)
