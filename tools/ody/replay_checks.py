"""Pure, stdlib-only pass/fail logic for replay_segments.py (importable without the openpilot build)."""
import bisect
import os
import re
import time
from dataclasses import dataclass, field

DEFAULT_FINGERPRINT = "HONDA_ODYSSEY_5G_MMR"
DEFAULT_SAFETY_MODEL = "hondaBosch"
DEFAULT_SAFETY_PARAM = 259
MATCH_TOL_NS = {"card": 5_000_000, "controlsd": 5_000_000, "plannerd": 25_000_000, "selfdrived": 5_000_000}

_SEG_RE = re.compile(r"^([0-9a-f]+)--([0-9a-z]+)--(\d+)$")


def pace_can_callback(callback, *, clock_ns=time.monotonic_ns, sleep=time.sleep):
  """Pace card's CAN input by recorded time so real ECU-query deadlines can expire during replay."""
  first_log_ns = first_clock_ns = None

  def receive(msg, config, frame):
    nonlocal first_log_ns, first_clock_ns
    if msg.which() == "can":
      now_ns = clock_ns()
      if first_log_ns is None:
        first_log_ns = msg.logMonoTime
        first_clock_ns = now_ns
      else:
        remaining_ns = first_clock_ns + msg.logMonoTime - first_log_ns - now_ns
        if remaining_ns > 0:
          sleep(remaining_ns / 1e9)
    return callback(msg, config, frame)

  return receive


@dataclass
class ProcResult:
  name: str
  crash: str | None = None
  valid: bool | None = None
  counts: dict[str, int] = field(default_factory=dict)


def match_by_time(rep_t: list[int], rec_t: list[int], tol_ns: int) -> list[tuple[int, int]]:
  """For each replayed time, the nearest recorded time within tol_ns (ties: smaller index). Both lists sorted."""
  out = []
  if not rep_t or not rec_t:
    return out
  for i, t in enumerate(rep_t):
    k = bisect.bisect_left(rec_t, t)
    best = None
    for j in (k - 1, k):
      if 0 <= j < len(rec_t):
        d = abs(rec_t[j] - t)
        if best is None or d < best[0] or (d == best[0] and j < best[1]):
          best = (d, j)
    if best is not None and best[0] <= tol_ns:
      out.append((i, best[1]))
  return out


def compare_series(rep: list[tuple[int, float]], rec: list[tuple[int, float]], tol_ns: int) -> dict:
  rep = sorted(rep, key=lambda x: x[0])
  rec = sorted(rec, key=lambda x: x[0])
  pairs = match_by_time([t for t, _ in rep], [t for t, _ in rec], tol_ns)
  diffs = [abs(rep[i][1] - rec[j][1]) for i, j in pairs]
  n = len(pairs)
  return {
    "matched": n,
    "total": len(rep),
    "max_abs": max(diffs) if n else None,
    "mean_abs": (sum(diffs) / n) if n else None,
  }


def compare_states(rep: list[tuple[int, object]], rec: list[tuple[int, object]], tol_ns: int) -> dict:
  """Like compare_series for non-numeric values: how many time-matched replayed values equal the recorded one."""
  rep = sorted(rep, key=lambda x: x[0])
  rec = sorted(rec, key=lambda x: x[0])
  pairs = match_by_time([t for t, _ in rep], [t for t, _ in rec], tol_ns)
  return {"matched": len(pairs), "equal": sum(1 for i, j in pairs if rep[i][1] == rec[j][1]), "total": len(rep)}


def segment_failures(procs: list[ProcResult], fingerprint: str | None, safety: list[tuple[str, int]], sendcan_with_msgs: int,
                     expect_fingerprint: str = DEFAULT_FINGERPRINT,
                     expect_safety: tuple[str, int] = (DEFAULT_SAFETY_MODEL, DEFAULT_SAFETY_PARAM)) -> list[str]:
  fails = []
  for p in procs:
    if p.crash:
      fails.append(f"{p.name}: crash {p.crash}")
    elif p.valid is False:
      fails.append(f"{p.name}: check_most_messages_valid is false")

  by_name = {p.name: p for p in procs}
  card = by_name.get("card")
  if card is not None and not card.crash:
    if fingerprint is None:
      fails.append("card: no carParams output")
    elif fingerprint != expect_fingerprint:
      fails.append(f"card: carFingerprint {fingerprint}, expected {expect_fingerprint}")
    if tuple(expect_safety) not in [tuple(s) for s in safety]:
      fails.append(f"card: no safety config {expect_safety[0]} {expect_safety[1]} (got {safety})")
    if sendcan_with_msgs == 0:
      fails.append("card: no sendcan frame carries messages")

  ctl = by_name.get("controlsd")
  if ctl is not None and not ctl.crash and ctl.counts.get("carControl", 0) == 0:
    fails.append("controlsd: no carControl output")
  pln = by_name.get("plannerd")
  if pln is not None and not pln.crash and pln.counts.get("longitudinalPlan", 0) == 0:
    fails.append("plannerd: no longitudinalPlan output")
  sd = by_name.get("selfdrived")
  if sd is not None and not sd.crash and sd.counts.get("selfdriveState", 0) == 0:
    fails.append("selfdrived: no selfdriveState output")
  return fails


def newest_first(names: list[str]) -> list[str]:
  keep = []
  for n in names:
    m = _SEG_RE.match(os.path.basename(n))
    if m:
      keep.append(((int(m.group(1), 16), int(m.group(3))), n))
  keep.sort(key=lambda x: x[0], reverse=True)
  return [n for _, n in keep]
