"""Decide the A/B replay result from saved logs.

replay_ab.sh replays the Honda routes on the sunnypilot base and on this build. This script reads the saved process logs of both
and decides: crashes, missing logs, invalid routes and unexpected message sets FAIL; value or message-count differences against
the base PASS and are listed for review. Classification uses only the standard library; openpilot is imported inside main().
"""
import argparse
import os
import sys
from collections import Counter
from dataclasses import dataclass, field

HONDA_CARS = ("HONDA", "HONDA2")
PROCS = ("card", "controlsd", "lagd")


def log_name(segment, proc, commit):
  return f"{segment}_{proc}_{commit}.zst".replace("|", "_")


@dataclass
class LogSummary:
  valid: bool
  counts: dict[str, int]


@dataclass
class PairVerdict:
  segment: str
  proc: str
  errors: list[str] = field(default_factory=list)
  count_diffs: dict[str, tuple[int, int]] = field(default_factory=dict)
  field_diffs: dict[str, int] = field(default_factory=dict)
  note: str | None = None


def classify(segment, proc, expected_subs, new, ref, new_fn="", ref_fn=""):
  v = PairVerdict(segment, proc)
  if new is None:
    v.errors.append(f"missing new log {new_fn}: this build's replay crashed or did not run")
  if ref is None:
    v.errors.append(f"missing reference log {ref_fn}: the base replay crashed or did not run")
  if new is not None and not new.valid:
    v.errors.append("Route did not have enough valid messages")
  if new is not None and set(new.counts) != set(expected_subs):
    v.errors.append(f"Expected messages: {sorted(expected_subs)}, but got: {sorted(new.counts)}")
  if not v.errors:
    for t in sorted(set(ref.counts) | set(new.counts)):
      a, b = ref.counts.get(t, 0), new.counts.get(t, 0)
      if a != b:
        v.count_diffs[t] = (a, b)
  return v


def add_value_diffs(verdict, diffs):
  if isinstance(diffs, str):
    verdict.note = diffs
  else:
    verdict.field_diffs = dict(Counter(str(d[1]) for d in diffs))


def msg_type_counts(field_diffs):
  out = {}
  for path, n in field_diffs.items():
    t = path.split(".")[0]
    out[t] = out.get(t, 0) + n
  return out


def failed(verdicts):
  return not verdicts or any(v.errors for v in verdicts)


def format_report(verdicts):
  lines = []
  for v in verdicts:
    head = f"{v.segment} {v.proc}: "
    if v.errors:
      lines.append(head + "FAIL")
      lines.extend(f"  - {e}" for e in v.errors)
    elif v.count_diffs:
      lines.append(head + "message counts differ from base (review)")
      lines.extend(f"  {t}: base {a}, new {b}" for t, (a, b) in sorted(v.count_diffs.items()))
    elif v.field_diffs:
      lines.append(head + f"{sum(v.field_diffs.values())} value differences (review)")
      by_type = msg_type_counts(v.field_diffs)
      lines.append("  by message type: " + ", ".join(f"{t} {n}" for t, n in sorted(by_type.items())))
      lines.extend(f"  {p}: {n}" for p, n in sorted(v.field_diffs.items()))
    elif v.note:
      lines.append(head + f"{v.note} (review)")
    else:
      lines.append(head + "identical to base")
  total = len(verdicts)
  if not verdicts:
    lines.append("REPLAY_AB: FAIL (no process logs to check)")
  elif failed(verdicts):
    n_err = sum(len(v.errors) for v in verdicts)
    n_bad = sum(1 for v in verdicts if v.errors)
    lines.append(f"REPLAY_AB: FAIL ({n_err} errors in {n_bad} of {total} process logs)")
  else:
    n_diff = sum(1 for v in verdicts if v.count_diffs or v.field_diffs or v.note)
    lines.append(f"REPLAY_AB: OK ({n_diff} of {total} process logs differ from base; review the lists above)")
  return "\n".join(lines)


def check_pairs(fakedata, base, new, pairs, load, compare):
  verdicts = []
  for segment, proc, subs in pairs:
    new_fn = os.path.join(fakedata, log_name(segment, proc, new))
    ref_fn = os.path.join(fakedata, log_name(segment, proc, base))
    loaded = {}
    bad = None
    for key, path in (("new", new_fn), ("ref", ref_fn)):
      loaded[key] = (None, None)
      if os.path.exists(path):
        try:
          loaded[key] = load(path)
        except Exception as e:
          bad = PairVerdict(segment, proc, errors=[f"could not read {path}: {e}"])
          break
    if bad is not None:
      verdicts.append(bad)
      continue
    new_sum, new_msgs = loaded["new"]
    ref_sum, ref_msgs = loaded["ref"]
    v = classify(segment, proc, subs, new_sum, ref_sum, new_fn, ref_fn)
    if not v.errors and not v.count_diffs:
      try:
        diffs = compare(ref_msgs, new_msgs, proc)
      except Exception as e:
        diffs = str(e)
      add_value_diffs(v, diffs)
    verdicts.append(v)
  return verdicts


def main(argv):
  ap = argparse.ArgumentParser(description=__doc__)
  ap.add_argument("--fakedata", required=True)
  ap.add_argument("--base", required=True)
  ap.add_argument("--new", required=True)
  args = ap.parse_args(argv)
  if not os.path.isdir(args.fakedata):
    print(f"REPLAY_AB: fakedata directory not found: {args.fakedata}")
    return 2

  from openpilot.tools.lib.logreader import LogReader
  from openpilot.selfdrive.test.process_replay.test_processes import CONFIGS, check_most_messages_valid, compare_logs, segments

  cfgs = {c.proc_name: c for c in CONFIGS}
  pairs = [(seg, proc, list(cfgs[proc].subs)) for car, seg in segments if car in HONDA_CARS for proc in PROCS]

  def load(path):
    msgs = list(LogReader(path))
    return LogSummary(check_most_messages_valid(msgs), dict(Counter(m.which() for m in msgs))), msgs

  def compare(ref_msgs, new_msgs, proc):
    cfg = cfgs[proc]
    return compare_logs(ref_msgs, new_msgs, list(cfg.ignore), [], cfg.tolerance)

  verdicts = check_pairs(args.fakedata, args.base, args.new, pairs, load, compare)
  print(format_report(verdicts))
  return 1 if failed(verdicts) else 0


if __name__ == "__main__":
  sys.exit(main(sys.argv[1:]))
