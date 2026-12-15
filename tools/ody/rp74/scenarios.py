"""Run the checkout's synthetic longitudinal Maneuver suite for RP-74.

Run from a built stock or fork checkout with its own Python and PYTHONPATH.
These tests use a simplified Civic plant and a scripted lead, not a vehicle
or recorded-road response. Each checkout's native scenario adapter is used.
"""
import argparse
from dataclasses import dataclass
import json
import math
from pathlib import Path

from planner_bench import checkout_revision

MPH_TO_MPS = 0.44704


@dataclass(frozen=True)
class Scenario:
  name: str
  duration: float
  initial_speed: float
  lead_relevancy: bool = False
  initial_distance_lead: float = 200.0
  breakpoints: tuple[float, ...] | None = None
  speed_lead_values: tuple[float, ...] | None = None
  prob_lead_values: tuple[float, ...] | None = None
  cruise_values: tuple[float, ...] | None = None
  force_decel: bool = False

  def maneuver_inputs(self):
    return {key: value for key, value in vars(self).items() if key not in {"name", "duration"} and value is not None}


SCENARIOS = (
  Scenario("lead_braking", 12, 18, True, 36, (0, 2, 8, 12), (18, 18, 0, 0), cruise_values=(18,) * 4),
  Scenario("lead_pull_away", 12, 0, True, 12, (0, 3, 8, 12), (0, 0, 8, 8), cruise_values=(16,) * 4),
  Scenario("lead_cut_in", 12, 18, True, 60, (0, 3, 3.05, 12), (12,) * 4, (0, 0, 1, 1), (18,) * 4),
  Scenario("cruise_plus_5mph", 12, 41 * MPH_TO_MPS, breakpoints=(0, 2, 2.05, 12),
           cruise_values=tuple(speed * MPH_TO_MPS for speed in (41, 41, 46, 46))),
  Scenario("cruise_speed_drop", 12, 20, breakpoints=(0, 2, 2.05, 12), cruise_values=(20, 20, 13, 13)),
  Scenario("force_decel", 18, 16, cruise_values=(16, 16), force_decel=True),
)


def summarize(scenario, rows):
  """Maneuver.evaluate returns time, ego/lead distances and speeds, accel, gap."""
  if len(rows) < 2 or any(len(row) != 7 or not all(map(math.isfinite, row)) for row in rows):
    raise ValueError("the synthetic maneuver trace is incomplete or non-finite")
  dt = [b[0] - a[0] for a, b in zip(rows, rows[1:], strict=False)]
  if any(delta <= 0 for delta in dt):
    raise ValueError("the synthetic maneuver trace has non-increasing times")
  times = scenario.breakpoints or (0, scenario.duration)
  lead_prob = scenario.prob_lead_values or (1,) * len(times)
  present = [row for row in rows if scenario.lead_relevancy and interpolate(row[0], times, lead_prob) > 0.5]
  min_ttc = min((max(0.0, row[6]) / (row[3] - row[4]) for row in present if row[3] > row[4]), default=None)
  settling_time = None
  if scenario.cruise_values is not None and not scenario.force_decel and not scenario.lead_relevancy:
    target = scenario.cruise_values[-1]
    transition = next((time for time, value in zip(times, scenario.cruise_values, strict=True) if value == target), times[-1])
    # Settled means the measured trace stays within 0.5 m/s for a full second.
    in_band_since = None
    for row in rows:
      if row[0] < transition or abs(row[3] - target) > 0.5:
        in_band_since = None
      elif in_band_since is None:
        in_band_since = row[0]
      elif row[0] - in_band_since >= 1:
        settling_time = in_band_since - transition
        break
  return {"minimum_detected_lead_gap_m": min((row[6] for row in present), default=None),
          "minimum_constant_velocity_ttc_s": min_ttc, "peak_deceleration_mps2": max(0.0, -min(row[5] for row in rows)),
          "peak_abs_jerk_mps3": max(abs(b[5] - a[5]) / delta for a, b, delta in zip(rows[:-1], rows[1:], dt, strict=True)),
          "time_to_settle_at_final_cruise_s": settling_time}


def interpolate(t, times, values):
  if t <= times[0]:
    return values[0]
  for left, right, low, high in zip(times[:-1], times[1:], values[:-1], values[1:], strict=True):
    if t <= right:
      return low + (high - low) * (t - left) / (right - left)
  return values[-1]


def run_cases(maneuver_type, cases):
  results = []
  for case in cases:
    maneuver = maneuver_type(case.name, case.duration, **case.maneuver_inputs())
    valid, rows = maneuver.evaluate()
    results.append({"case": case.name, "inputs": case.maneuver_inputs(), "native_check_passed": bool(valid),
                    "metrics": summarize(case, rows)})
  return results


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("output", type=Path)
  parser.add_argument("--case", choices=tuple(case.name for case in SCENARIOS))
  args = parser.parse_args()

  from openpilot.common.prefix import OpenpilotPrefix
  from openpilot.selfdrive.test.longitudinal_maneuvers.maneuver import Maneuver

  with OpenpilotPrefix():
    report = {"kind": "synthetic_closed_loop", "revision": checkout_revision(),
              "plant": "Checkout-native Civic Maneuver, instantaneous acceleration, scripted lead trajectory",
              "scenarios": run_cases(Maneuver, [case for case in SCENARIOS if args.case in (None, case.name)])}
  with args.output.open("x", encoding="utf-8") as file:
    file.write(json.dumps(report, indent=2, allow_nan=False) + "\n")
  return 0 if all(case["native_check_passed"] for case in report["scenarios"]) else 1


if __name__ == "__main__":
  raise SystemExit(main())
