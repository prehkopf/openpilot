#!/usr/bin/env python3
# Replay card + controlsd + plannerd + selfdrived from this checkout on recorded Odyssey segments and check the outputs.
# Exit code 1 on a crash, invalid messages, wrong fingerprint/safety config, empty sendcan, or no controlsd/plannerd/selfdrived
# (selfdriveState) output.
# usage: replay_segments.py [--fingerprint F] [--safety-model M] [--safety-param N] <segment dir or rlog.zst> [...]
#        replay_segments.py --pick-newest-long DIR   (prints the newest segment under DIR that ran openpilot long, exit 1 if none)
#   e.g. replay_segments.py ~/rlogs/00000008--83edc4fea4--10
import argparse
import os
import sys
from dataclasses import replace
from openpilot.tools.lib.logreader import LogReader
from openpilot.selfdrive.test.process_replay.process_replay import get_process_config, replay_process, replay_process_with_name, check_most_messages_valid
from replay_checks import (DEFAULT_FINGERPRINT, DEFAULT_SAFETY_MODEL, DEFAULT_SAFETY_PARAM, MATCH_TOL_NS,
                           ProcResult, compare_series, compare_states, newest_first, pace_can_callback, segment_failures)

PROCS = ("card", "controlsd", "plannerd", "selfdrived")


def rlog_path(arg):
  return os.path.join(arg, "rlog.zst") if os.path.isdir(arg) else arg


def has_openpilot_long(seg):
  try:
    for m in LogReader(rlog_path(seg)):
      if m.which() == "carParams":
        return bool(m.carParams.openpilotLongitudinalControl)
  except Exception:
    return False
  return False


def pick_newest_long(d):
  if not os.path.isdir(d):
    return 1
  segs = [os.path.join(d, n) for n in newest_first(os.listdir(d))]
  segs = [s for s in segs if os.path.isfile(os.path.join(s, "rlog.zst"))][:50]
  for s in segs:
    if has_openpilot_long(s):
      print(s)
      return 0
  return 1


def fmt(r):
  if r["matched"] == 0:
    return f"matched 0/{r['total']}"
  return f"matched {r['matched']}/{r['total']} max_abs {r['max_abs']:.3f} mean_abs {r['mean_abs']:.3f}"


def series(msgs, which, getter):
  return [(int(m.logMonoTime), float(getter(getattr(m, which)))) for m in msgs if m.which() == which]


def replay_segment(seg, args):
  lr = list(LogReader(rlog_path(seg)))
  print(f"===== {seg}: {len(lr)} msgs =====")
  results = []
  fingerprint, safety, sendcan_with_msgs = None, [], 0
  for proc in PROCS:
    try:
      if proc == "card":
        # Mid-route logs do not necessarily include the ECU's startup response.
        # Give the real ECU-query timeouts recorded time to elapse, without
        # changing the query, inventing a response or skipping any CAN input.
        cfg = get_process_config(proc)
        paced_cfg = replace(cfg, should_recv_callback=pace_can_callback(cfg.should_recv_callback))
        out = replay_process(paced_cfg, lr, disable_progress=True)
      else:
        out = replay_process_with_name(proc, lr, disable_progress=True)
    except Exception as e:
      res = ProcResult(proc, crash=f"{type(e).__name__}: {str(e)[:300]}")
      print(f"  {proc}: CRASH {res.crash}")
      results.append(res)
      continue
    counts = {}
    for m in out:
      counts[m.which()] = counts.get(m.which(), 0) + 1
    res = ProcResult(proc, valid=bool(check_most_messages_valid(out)), counts=counts)
    results.append(res)
    # the message count varies run to run in the replay harness; values are compared by logMonoTime
    print(f"  {proc}: {len(out)} msgs {counts} valid={res.valid}")
    tol = MATCH_TOL_NS[proc]
    if proc == "card":
      cp = next((m.carParams for m in out if m.which() == "carParams"), None)
      if cp is not None:
        fingerprint = cp.carFingerprint
        safety = [(str(s.safetyModel), int(s.safetyParam)) for s in cp.safetyConfigs]
        print(f"    CP {cp.carFingerprint} long={cp.openpilotLongitudinalControl} delay={cp.longitudinalActuatorDelay:.2f} safety={safety}")
      sendcan = [m for m in out if m.which() == "sendcan"]
      sendcan_with_msgs = sum(1 for m in sendcan if len(m.sendcan) > 0)
      print(f"    sendcan frames with msgs: {sendcan_with_msgs}/{len(sendcan)}")
      rep = series(out, "carState", lambda c: c.vEgo)
      rec = series(lr, "carState", lambda c: c.vEgo)
      if rep and rec:
        print(f"    vEgo range {min(v for _, v in rep):.1f}..{max(v for _, v in rep):.1f} m/s " +
              f"(recorded {min(v for _, v in rec):.1f}..{max(v for _, v in rec):.1f})")
      print(f"    vEgo vs recorded: {fmt(compare_series(rep, rec, tol))}")
    elif proc == "controlsd":
      cc = [m.carControl for m in out if m.which() == "carControl"]
      if cc:
        acc = [c.actuators.accel for c in cc]
        tq = [c.actuators.torque for c in cc]
        print(f"    enabled {sum(1 for c in cc if c.enabled)}/{len(cc)}; accel range {min(acc):.2f}..{max(acc):.2f}; torque range {min(tq):.2f}..{max(tq):.2f}")
      rep = series(out, "carControl", lambda c: c.actuators.accel)
      rec = series(lr, "carControl", lambda c: c.actuators.accel)
      print(f"    accel vs recorded: {fmt(compare_series(rep, rec, tol))}")
    elif proc == "plannerd":
      rep = series(out, "longitudinalPlan", lambda p: p.aTarget)
      rec = series(lr, "longitudinalPlan", lambda p: p.aTarget)
      print(f"    aTarget vs recorded: {fmt(compare_series(rep, rec, tol))}")
    else:  # selfdrived
      rep = [(int(m.logMonoTime), (bool(m.selfdriveState.enabled), str(m.selfdriveState.state))) for m in out if m.which() == "selfdriveState"]
      rec = [(int(m.logMonoTime), (bool(m.selfdriveState.enabled), str(m.selfdriveState.state))) for m in lr if m.which() == "selfdriveState"]
      print(f"    enabled {sum(1 for _, v in rep if v[0])}/{len(rep)}")
      r = compare_states(rep, rec, tol)
      print(f"    enabled/state vs recorded: {r['equal']}/{r['matched']} equal (matched {r['matched']}/{r['total']})")
  return segment_failures(results, fingerprint, safety, sendcan_with_msgs, args.fingerprint, (args.safety_model, args.safety_param))


def main(argv):
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("segments", nargs="*")
  parser.add_argument("--fingerprint", default=DEFAULT_FINGERPRINT)
  parser.add_argument("--safety-model", default=DEFAULT_SAFETY_MODEL)
  parser.add_argument("--safety-param", type=int, default=DEFAULT_SAFETY_PARAM)
  parser.add_argument("--pick-newest-long", metavar="DIR")
  args = parser.parse_args(argv)

  if args.pick_newest_long:
    return pick_newest_long(args.pick_newest_long)
  if not args.segments:
    parser.error("give at least one segment dir or rlog.zst (or --pick-newest-long DIR)")

  total = 0
  for seg in args.segments:
    fails = replay_segment(seg, args)
    for f in fails:
      print(f"  FAIL {f}")
    total += len(fails)
  print("REPLAY: OK" if total == 0 else f"REPLAY: FAILED ({total} problems)")
  return 1 if total else 0


if __name__ == "__main__":
  sys.exit(main(sys.argv[1:]))
