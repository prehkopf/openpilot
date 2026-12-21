"""Descriptive offline following and driver intervention report from existing rlogs."""

import argparse
import glob
import json
import math
from collections import defaultdict
from dataclasses import dataclass

import numpy as np

MPH = 2.236936
MAX_AGE_S = 0.25  # reject missing or stale streams rather than treating them as disengaged


@dataclass(frozen=True)
class Row:
  t: float
  speed: float
  acceleration: float
  distance: float
  relative_speed: float
  lead_speed: float
  present: bool
  radar: bool
  probability: float
  long_active: bool
  cruise_enabled: bool
  personality: str
  gas: bool
  brake: bool
  continuity: int = 0

  @property
  def mode(self):
    if self.long_active:
      return "assisted"
    return "other_cruise" if self.cruise_enabled else "manual_candidate"

  @property
  def usable_lead(self):
    return self.present and self.distance > 0 and all(math.isfinite(v) for v in (
      self.speed, self.acceleration, self.distance, self.relative_speed, self.lead_speed, self.probability,
    ))


def speed_band(speed):
  return next(label for limit, label in ((25, "<25"), (45, "25-45"), (65, "45-65"), (math.inf, ">=65")) if speed * MPH < limit)


def distribution(values):
  return dict(zip(("p10", "median", "p90"), map(float, np.percentile(values, [10, 50, 90])), strict=True))


def summarize(rows):
  groups = defaultdict(list)
  for row in rows:
    if row.usable_lead and row.speed > 0.5:
      key = (row.mode, row.personality if row.long_active else "n/a", speed_band(row.speed), "radar" if row.radar else "vision")
      groups[key].append(row)
  return [
    {"mode": mode, "personality": personality, "mph_band": band, "lead_source": source, "samples": len(group),
     "headway_s": distribution([r.distance / r.speed for r in group]),
     "lead_probability": distribution([r.probability for r in group]),
     "gas_samples": sum(r.gas for r in group), "brake_samples": sum(r.brake for r in group)}
    for (mode, personality, band, source), group in sorted(groups.items())
  ]


def episodes(rows):
  """Describe responses to lead motion, never infer that a particular response is preferred."""
  results = []
  pending = None
  response_s = None
  gas_first = False
  brake_seen = False
  previous = None
  for row in rows:
    if (previous is None or not row.usable_lead or not previous.usable_lead
        or not 0 < row.t - previous.t <= MAX_AGE_S or row.mode != previous.mode
        or row.continuity != previous.continuity or row.radar != previous.radar):
      pending = None
      previous = row
      continue
    if pending is None:
      if previous.speed <= 0.5 and row.speed <= 0.5 and previous.lead_speed <= 0.5 < row.lead_speed:
        pending = ("resume", row)
      elif row.speed > 0.5 and previous.relative_speed <= 2 < row.relative_speed:
        pending = ("pull_away", row)
      if pending is not None:
        response_s, gas_first, brake_seen = None, False, False
    if pending is not None:
      kind, start = pending
      elapsed = row.t - start.t
      responded = row.speed > 0.5 if kind == "resume" else row.acceleration > 0.3
      if response_s is None:
        gas_first |= row.gas
        if responded:
          response_s = elapsed
      brake_seen |= row.brake
      if elapsed >= 5 or (kind == "resume" and response_s is not None):
        results.append({"kind": kind, "mode": start.mode, "response_s": response_s,
                        "observed_s": elapsed, "gap_change_m": row.distance - start.distance,
                        "gas_before_or_at_response": gas_first, "brake_seen": brake_seen})
        pending = None
    previous = row
  return results


def read_segment(messages):
  """Join only valid, recent car/control/personality observations on each radar timestamp."""
  latest = {}
  continuity = 0
  for msg in messages:
    kind = msg.which()
    t = msg.logMonoTime * 1e-9
    if kind in ("carState", "carControl", "selfdriveState"):
      latest[kind] = (t, msg.valid, getattr(msg, kind))
    elif kind == "radarState":
      if not msg.valid or not all(kind in latest and latest[kind][1] and 0 <= t - latest[kind][0] <= MAX_AGE_S
                                  for kind in ("carState", "carControl", "selfdriveState")):
        continuity += 1
        continue
      car, control, state = (latest[kind][2] for kind in ("carState", "carControl", "selfdriveState"))
      lead = msg.radarState.leadOne
      yield Row(t, car.vEgo, car.aEgo, lead.dRel, lead.vRel, lead.vLead, lead.present, lead.radar,
                lead.modelProb, control.longActive, car.cruiseState.enabled, str(state.personality), car.gasPressed, car.brakePressed, continuity)


def main():
  from openpilot.tools.lib.logreader import LogReader

  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("route_prefix", nargs="+")
  parser.add_argument("--driver-confirmed", action="store_true", help="operator has confirmed these routes belong to one driver")
  args = parser.parse_args()
  rows = []
  events = []
  for prefix in args.route_prefix:
    files = sorted(glob.glob(f"{prefix}--*/rlog.zst"), key=lambda fn: int(fn.replace("\\", "/").split("--")[-1].split("/")[0]))
    if not files:
      parser.error("a specified route prefix has no local rlogs")
    for filename in files:
      segment = list(read_segment(LogReader(filename)))
      rows.extend(segment)
      events.extend(episodes(segment))
  if not rows:
    parser.error("no valid joined observations")
  print(json.dumps({"driver_confirmed": args.driver_confirmed, "observations": len(rows),
                    "following": summarize(rows), "episodes": events}, indent=2))


if __name__ == "__main__":
  main()
