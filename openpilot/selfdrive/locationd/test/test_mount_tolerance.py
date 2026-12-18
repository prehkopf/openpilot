"""
MVL widened calibrationd's spread limits and locationd's invalid-input limit for mount tolerance.
Comma's test_calibration_auto_reset, test_consistent_gyro_spikes and test_consistent_timing_spikes
are deselected in tools/ody/prepush.sh. This file pins MVL's values instead.
"""
import numpy as np

from openpilot.common.test import OpenpilotTestCase
from openpilot.cereal import log
from openpilot.selfdrive.locationd.calibrationd import Calibrator, BLOCK_SIZE, INPUTS_NEEDED, INPUTS_WANTED, MIN_SPEED_FILTER, \
                                                         HEIGHT_INIT, MAX_ALLOWED_YAW_SPREAD, MAX_ALLOWED_PITCH_SPREAD, \
                                                         PITCH_LIMITS, YAW_LIMITS, sanity_clip
from openpilot.selfdrive.locationd.locationd import INPUT_INVALID_LIMIT, INPUT_INVALID_RECOVERY


def feed(c, pitch, yaw, cycles):
  v = MIN_SPEED_FILTER + 1
  for _ in range(cycles):
    c.handle_v_ego(v)
    # tan makes the observed pitch and yaw exactly pitch and yaw
    c.handle_cam_odom([v, np.tan(yaw) * v, -np.tan(pitch) * v],
                      [0.0, 0.0, 0.0],
                      [0.0, 0.0, 0.0],
                      [1e-3, 1e-3, 1e-3],
                      [0.0, 0.0, HEIGHT_INIT.item()],
                      [1e-3, 1e-3, 1e-3])


class TestMountTolerance(OpenpilotTestCase):
  def _calibrated_at_pitch(self, pitch):
    c = Calibrator(param_put=False)
    c.reset(np.array([0.0, pitch, 0.0]), valid_blocks=INPUTS_WANTED)
    c.update_status()
    assert c.cal_status == log.ExtrinsicsCalibration.Status.calibrated
    return c

  def test_calibrationd_limits_pinned(self):
    # comma uses 2 deg yaw / 4 deg pitch
    np.testing.assert_allclose(MAX_ALLOWED_YAW_SPREAD, np.radians(20))
    np.testing.assert_allclose(MAX_ALLOWED_PITCH_SPREAD, np.radians(40))
    np.testing.assert_array_equal(PITCH_LIMITS, np.array([-0.19074112085129739, 0.57]))
    np.testing.assert_array_equal(YAW_LIMITS, np.array([-0.16912048084718224, 0.16912048084718235]))

  def test_locationd_input_invalid_pinned(self):
    # comma: INPUT_INVALID_LIMIT 2.0; MVL 5x for vibrations on temporary mounts
    assert INPUT_INVALID_LIMIT == 10.0
    assert INPUT_INVALID_RECOVERY == 10.0

  def test_pitch_spread_past_comma_stays_calibrated(self):
    c = Calibrator(param_put=False)
    feed(c, 0.0, 0.0, BLOCK_SIZE * INPUTS_NEEDED)
    assert c.valid_blocks == INPUTS_NEEDED
    assert c.cal_status == log.ExtrinsicsCalibration.Status.calibrated

    feed(c, 0.2, 0.0, BLOCK_SIZE + 10)
    assert c.valid_blocks == INPUTS_NEEDED + 1
    assert c.cal_status == log.ExtrinsicsCalibration.Status.calibrated
    assert c.calib_spread[1] > np.radians(4)  # comma would reset here
    np.testing.assert_allclose(c.calib_spread[1], 0.2, atol=1e-6)

  def test_pitch_spread_36deg_stays_calibrated(self):
    c = self._calibrated_at_pitch(-0.18)
    feed(c, 0.63, 0.0, BLOCK_SIZE + 10)  # block becomes pitch 0.45, spread 0.63 rad ~ 36 deg
    assert c.cal_status == log.ExtrinsicsCalibration.Status.calibrated
    assert c.valid_blocks == INPUTS_WANTED
    np.testing.assert_allclose(c.calib_spread[1], 0.63, atol=1e-6)

  def test_pitch_spread_past_40deg_recalibrates(self):
    """The blocks sit near both pitch limits (-0.18 and 0.575)."""
    c = self._calibrated_at_pitch(-0.18)
    feed(c, 0.80, 0.0, BLOCK_SIZE + 10)  # composed pitch 0.62 is clipped to 0.575, spread 0.755 rad > 40 deg
    assert c.valid_blocks == 1
    assert c.cal_status == log.ExtrinsicsCalibration.Status.recalibrating

  def test_yaw_spread_cannot_trigger_reset(self):
    """
    sanity_clip keeps yaw within +-(0.169 + 0.005) rad, so the largest yaw spread is about 0.348 rad,
    just under the 20 deg limit (0.349 rad). In this build only a pitch change can trigger the
    mount-moved recalibration. If this assertion fails, someone narrowed MAX_ALLOWED_YAW_SPREAD or
    widened YAW_LIMITS. That must be a deliberate choice, so update this test on purpose.
    """
    reachable = sanity_clip(np.array([0.0, 0.0, 1.0]))[2] - sanity_clip(np.array([0.0, 0.0, -1.0]))[2]
    assert reachable < MAX_ALLOWED_YAW_SPREAD
