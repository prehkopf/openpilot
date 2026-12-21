from dataclasses import replace
from types import SimpleNamespace

from tools.ody.drive_report.follow_report import Row, episodes, read_segment, summarize


def row(t=0, **changes):
  return replace(Row(t, 20, 0, 40, 0, 20, True, True, 0.9, False, False, "standard", False, False), **changes)


def test_manual_assisted_and_other_cruise_are_distinct():
  groups = summarize([row(), row(long_active=True), row(cruise_enabled=True), row(radar=False), row(present=False), row(speed=0)])
  assert [(g["mode"], g["lead_source"], g["samples"]) for g in groups] == [
    ("assisted", "radar", 1), ("manual_candidate", "radar", 1), ("manual_candidate", "vision", 1), ("other_cruise", "radar", 1),
  ]
  assert groups[0]["headway_s"] == {"p10": 2, "median": 2, "p90": 2}
  assert groups[0]["mph_band"] == "25-45"


def test_pull_away_uses_timestamps_and_observes_gap_over_five_seconds():
  rows = [row(0), row(0.1, relative_speed=3)]
  rows.extend(row(0.1 + i * 0.2, relative_speed=3, acceleration=0.4 if i >= 3 else 0, distance=40+i) for i in range(1, 26))
  result, = episodes(rows)
  assert result["kind"] == "pull_away"
  assert abs(result["response_s"] - 0.6) < 1e-9
  assert result["observed_s"] == 5
  assert result["gap_change_m"] == 25


def test_resume_and_gas_first():
  rows = [row(0, speed=0, lead_speed=0), row(0.1, speed=0, lead_speed=1),
          row(0.29, speed=0, lead_speed=1, gas=True), row(0.5, speed=0.6, lead_speed=1)]
  result, = episodes(rows)
  assert result["kind"] == "resume"
  assert result["response_s"] == 0.4
  assert result["gas_before_or_at_response"]


def test_gap_or_invalid_lead_does_not_make_a_response_episode():
  rows = [row(0, speed=0, lead_speed=0), row(0.1, speed=0, lead_speed=1), row(0.5, speed=1, lead_speed=1)]
  assert episodes(rows) == []
  rows[2] = row(0.2, speed=1, lead_speed=1, present=False)
  assert episodes(rows) == []
  rows[2] = row(0.2, speed=1, lead_speed=1, continuity=1)
  assert episodes(rows) == []


def message(kind, t, value, valid=True):
  return SimpleNamespace(which=lambda: kind, logMonoTime=round(t * 1e9), valid=valid, **{kind: value})


def test_read_segment_does_not_infer_manual_from_missing_or_invalid_control():
  state = SimpleNamespace(vEgo=20, aEgo=0, cruiseState=SimpleNamespace(enabled=False), gasPressed=False, brakePressed=False)
  radar = SimpleNamespace(leadOne=SimpleNamespace(dRel=40, vRel=0, vLead=20, present=True, radar=True, modelProb=0.9))
  data = [message("carState", 0, state), message("selfdriveState", 0, SimpleNamespace(personality="standard")),
          message("radarState", 0.01, radar), message("carControl", 0.02, SimpleNamespace(longActive=False), False),
          message("radarState", 0.03, radar), message("carControl", 0.04, SimpleNamespace(longActive=False)),
          message("radarState", 0.05, radar, False), message("radarState", 0.06, radar), message("radarState", 0.31, radar)]
  actual, = read_segment(data)
  assert actual.mode == "manual_candidate"
  assert abs(actual.t - 0.06) < 1e-9
