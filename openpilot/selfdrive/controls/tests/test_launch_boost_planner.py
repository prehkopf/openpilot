"""
Runs the green-light launch inside LongitudinalPlanner and checks that it never beats the lead or cruise targets.
"""
from typing import cast

import numpy as np

from openpilot.cereal import custom, messaging
from opendbc.car import structs
from opendbc.car.interfaces import ACCEL_MIN
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlanner, LongitudinalPlanSource
from openpilot.selfdrive.controls.lib.longitudinal_planner import CONTROL_N_T_IDX
from openpilot.selfdrive.controls.lib.drive_helpers import get_accel_from_plan
from openpilot.selfdrive.controls.lib.launch_boost import LAUNCH_MAX_ACCEL
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.sunnypilot.selfdrive.controls.lib.dec.dec import DynamicExperimentalController

ACTUATOR_DELAY = 0.5  # Odyssey longitudinalActuatorDelay
MODEL_ACCEL = 0.2  # the model's creeping desiredAcceleration
PLAN_CREEP_S = 0.5
PLAN_ACCEL = 0.8  # the plan reaches 2.4 m/s at 3.5 s (committed), and the launch asks about 0.8
STOP_FRAMES = 40  # lets the jerk-limited a_cruise climb to its ceiling so cruise doesn't win by accident
LAUNCH_V = 0.3
LEAD_DREL = 5.0
LOW_CRUISE_KPH = 1.0
CRUISE_KPH = 100.0

T = np.array(ModelConstants.T_IDXS)
PLAN_V = np.clip((T - PLAN_CREEP_S) * PLAN_ACCEL, 0, None).tolist()
PLAN_A = np.where(T >= PLAN_CREEP_S, PLAN_ACCEL, 0.0).tolist()


class MockDec:
  def __init__(self, active: bool, mode: str):
    self._active = active
    self._mode = mode

  def update(self, sm):
    pass

  def active(self) -> bool:
    return self._active

  def mode(self) -> str:
    return self._mode

  def enabled(self) -> bool:
    return True


class MockSubMaster(dict):
  def __init__(self, services: dict):
    super().__init__(services)
    self.valid = dict.fromkeys(services, True)
    self.logMonoTime = dict.fromkeys(services, 0)
    self.updated = dict.fromkeys(services, True)
    self.recv_frame = dict.fromkeys(services, 1)

  def all_checks(self, service_list=None) -> bool:
    return True


def build_sm(*, experimental_mode: bool, standstill: bool, v_ego: float, v_cruise_kph: float = CRUISE_KPH, lead: bool = False) -> MockSubMaster:
  services = {}
  for service in ("controlsState", "vehicleParameters", "carStateSP", "liveMapDataSP", "gpsLocationExternal", "gpsLocation"):
    services[service] = getattr(messaging.new_message(service), service)

  radar = messaging.new_message('radarState')
  if lead:
    radar.radarState.leadOne.present = True
    radar.radarState.leadOne.dRel = LEAD_DREL
    radar.radarState.leadOne.vLead = 0.0
    radar.radarState.leadOne.aLeadK = 0.0
    radar.radarState.leadOne.aLeadTau = 1.5
    radar.radarState.leadOne.modelProb = 1.0
  services['radarState'] = radar.radarState.as_reader()

  car_state = messaging.new_message('carState')
  car_state.carState.vEgo = v_ego
  car_state.carState.standstill = standstill
  car_state.carState.vCruise = v_cruise_kph
  car_state.carState.vCruiseCluster = v_cruise_kph
  services['carState'] = car_state.carState.as_reader()

  selfdrive_state = messaging.new_message('selfdriveState')
  selfdrive_state.selfdriveState.experimentalMode = experimental_mode
  selfdrive_state.selfdriveState.enabled = True
  services['selfdriveState'] = selfdrive_state.selfdriveState.as_reader()

  car_control = messaging.new_message('carControl')
  car_control.carControl.enabled = True
  services['carControl'] = car_control.carControl.as_reader()

  model = messaging.new_message('modelV2')
  model.modelV2.orientationRate.z = [0.01] * 33  # nonzero: a straight path divides by zero in SCC vision
  model.modelV2.position.x = [float(i) for i in range(33)]
  model.modelV2.velocity.x = PLAN_V
  model.modelV2.acceleration.x = PLAN_A
  model.modelV2.action.desiredAcceleration = MODEL_ACCEL
  model.modelV2.action.shouldStop = False
  services['modelV2'] = model.modelV2.as_reader()

  return MockSubMaster(services)


def build_planner(dec_active: bool, dec_mode: str) -> LongitudinalPlanner:
  CP = structs.CarParams()
  CP.steerRatio = 15.0
  CP.wheelbase = 2.7
  CP.longitudinalActuatorDelay = ACTUATOR_DELAY
  CP_SP = custom.CarParamsSP.new_message().as_reader()

  planner = LongitudinalPlanner(CP, CP_SP)
  planner.dec = cast(DynamicExperimentalController, MockDec(dec_active, dec_mode))
  return planner


def launch(planner: LongitudinalPlanner, **sm_kwargs) -> LongitudinalPlanner:
  for _ in range(STOP_FRAMES):
    planner.update(build_sm(standstill=True, v_ego=0.0, **sm_kwargs))
  planner.update(build_sm(standstill=False, v_ego=LAUNCH_V, **sm_kwargs))
  return planner


def mpc_accel(planner: LongitudinalPlanner) -> float:
  return get_accel_from_plan(planner.v_desired_trajectory, planner.a_desired_trajectory, CONTROL_N_T_IDX, action_t=ACTUATOR_DELAY + DT_MDL)


def test_launch_raises_model_accel_without_lead():
  # with no lead and a high set speed, the launch lifts the e2e candidate and it wins
  planner = launch(build_planner(False, 'acc'), experimental_mode=True)
  assert MODEL_ACCEL + 1e-6 < planner.output_a_target <= LAUNCH_MAX_ACCEL + 1e-6
  assert planner.mpc.source == LongitudinalPlanSource.e2e
  assert planner.green_light_launch.active


def test_launch_never_beats_stopped_lead():
  # a stopped lead 5 m ahead keeps the MPC candidate on top even though the launch fired
  planner = launch(build_planner(False, 'acc'), experimental_mode=True, lead=True)
  assert planner.green_light_launch.active
  assert planner.output_a_target <= max(mpc_accel(planner), ACCEL_MIN) + 1e-6
  assert planner.mpc.source != LongitudinalPlanSource.e2e


def test_low_set_speed_caps_launch():
  # a very low set speed keeps the cruise candidate on top even though the launch fired
  planner = launch(build_planner(False, 'acc'), experimental_mode=True, v_cruise_kph=LOW_CRUISE_KPH)
  assert planner.green_light_launch.active
  assert planner.output_a_target <= planner.a_cruise + 1e-6
  assert planner.mpc.source != LongitudinalPlanSource.e2e


def test_no_launch_when_dec_holds_acc():
  # DEC holding ACC makes is_e2e false, so the launch stays off and e2e is not a candidate
  planner = launch(build_planner(True, 'acc'), experimental_mode=True)
  assert not planner.green_light_launch.active
  assert planner.mpc.source != LongitudinalPlanSource.e2e


def test_no_launch_when_experimental_off():
  # Experimental mode off makes is_e2e false, so the launch stays off and e2e is not a candidate
  planner = launch(build_planner(False, 'acc'), experimental_mode=False)
  assert not planner.green_light_launch.active
  assert planner.mpc.source != LongitudinalPlanSource.e2e
