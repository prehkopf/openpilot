# Every userBookmark in one or more routes: what the van was doing at that moment and in the 10 s before it.
# Also counts steering-wheel bookmarks (CANCEL double-taps counted in selfdriveStateSP.wheelBookmarkCount) that never became a userBookmark.
# usage: bookmarks.py <route prefix> [<route prefix> ...]
import glob
import re
import sys
from concurrent.futures import ProcessPoolExecutor

MPH = 2.23694
WINDOW = 10.0  # seconds before a bookmark
MATCH = 1.0  # a wheel step counts as saved when a userBookmark lies within this many seconds


def seg_number(path):
  folder = re.split(r"[/\\]", str(path))[-2]
  return int(folder.rsplit("--", 1)[-1])


def segment_files(prefix):
  return sorted(glob.glob(f"{prefix}--*/rlog.zst"), key=seg_number)


def read_segment(fn):
  from openpilot.tools.lib.logreader import LogReader

  samples, bookmarks, wheel = [], [], []
  seg = seg_number(fn)
  ss = {"enabled": False, "alert": ""}
  long_active = False
  dec_state, dec_reason = "-", "-"
  last_count = None
  try:
    for m in LogReader(fn):
      w = m.which()
      t = m.logMonoTime * 1e-9
      if w == "selfdriveState":
        ss = {"enabled": bool(m.selfdriveState.enabled), "alert": str(m.selfdriveState.alertText1)}
      elif w == "carControl":
        long_active = bool(m.carControl.longActive)
      elif w == "longitudinalPlanSP":
        dec_state, dec_reason = str(m.longitudinalPlanSP.dec.state), str(m.longitudinalPlanSP.dec.reason)
      elif w == "selfdriveStateSP":
        count = int(m.selfdriveStateSP.wheelBookmarkCount)
        if last_count is None or count != last_count:
          wheel.append((t, {"seg": seg, "count": count}))
          last_count = count
      elif w == "userBookmark":
        bookmarks.append((t, {"seg": seg}))
      elif w == "carState":
        cs = m.carState
        samples.append((t, {"seg": seg, "v": cs.vEgo, "a": cs.aEgo, "brake": bool(cs.brakePressed), "gas": bool(cs.gasPressed),
                            "steer": bool(cs.steeringPressed), "enabled": ss["enabled"], "long": long_active,
                            "dec_state": dec_state, "dec_reason": dec_reason, "alert": ss["alert"]}))
  except Exception as e:
    print(f"  ! {fn}: {type(e).__name__}: {e}"[:160])
  return samples, bookmarks, wheel


def yn(x):
  return "Y" if x else "N"


def bookmark_lines(route, samples, bookmarks, wheel):
  """Pure: report lines for one route. Inputs are joined across segments in segment order."""
  if samples:
    t0 = samples[0][0]
  elif bookmarks:
    t0 = bookmarks[0][0]
  else:
    t0 = wheel[0][0] if wheel else 0.0

  lines = []
  for tb, bf in bookmarks:
    minute = (tb - t0) / 60
    window = [f for t, f in samples if tb - WINDOW <= t <= tb]
    if samples:
      ctx = samples[0][1]
      for t, f in samples:
        if t <= tb:
          ctx = f
        else:
          break
      amin = min((f["a"] for f in window), default=None)
      amax = max((f["a"] for f in window), default=None)
      a_txt = f"{amin:5.2f}..{amax:5.2f}" if window else "-"
      head = " | ".join([f'{ctx["v"] * MPH:5.1f} mph',
                         f'engaged {yn(ctx["enabled"])} op long {yn(ctx["long"])}',
                         f'DEC {ctx["dec_state"]}/{ctx["dec_reason"]}',
                         f'alert "{ctx["alert"] or "-"}"'])
      tail = " ".join([f"aEgo {a_txt}", f'brake {yn(any(f["brake"] for f in window))}', f'gas {yn(any(f["gas"] for f in window))}',
                       f'steer override {yn(any(f["steer"] for f in window))}'])
    else:
      head = '    - mph | engaged - op long - | DEC - | alert "-"'
      tail = "aEgo - brake N gas N steer override N"
    lines.append(f'  bookmark {route} seg {bf["seg"]} at {minute:6.2f} min | {head} | 10 s before: {tail}')

  lost = []
  for i in range(1, len(wheel)):
    tw, wf = wheel[i]
    if wf["count"] == wheel[i - 1][1]["count"] or wf["count"] == 0:
      continue
    if not any(abs(tb - tw) <= MATCH for tb, _ in bookmarks):
      lost.append(f'  lost wheel bookmark {route} seg {wf["seg"]} at {(tw - t0) / 60:6.2f} min (count {wf["count"]}, no userBookmark within 1 s)')

  out = [f"=== {route}: bookmarks {len(bookmarks)}, lost wheel bookmarks {len(lost)}"]
  if not bookmarks:
    out.append(f"  none: no userBookmark in {route}")
  return out + lines + lost


def analyze(prefix):
  files = segment_files(prefix)
  with ProcessPoolExecutor() as ex:
    results = list(ex.map(read_segment, files))
  samples = [s for r in results for s in r[0]]
  bookmarks = [b for r in results for b in r[1]]
  wheel = [x for r in results for x in r[2]]
  return samples, bookmarks, wheel


def main():
  if len(sys.argv) < 2:
    print("usage: bookmarks.py <route prefix> [<route prefix> ...]")
    sys.exit(2)
  total_b, total_l = 0, 0
  for prefix in sys.argv[1:]:
    route = prefix.rstrip("/").rsplit("/", 1)[-1]
    samples, bookmarks, wheel = analyze(prefix)
    lines = bookmark_lines(route, samples, bookmarks, wheel)
    for line in lines:
      print(line)
    total_b += len(bookmarks)
    total_l += sum(1 for line in lines if line.startswith("  lost wheel bookmark"))
  print(f"TOTAL bookmarks {total_b}, lost wheel bookmarks {total_l}")


if __name__ == "__main__":
  main()
