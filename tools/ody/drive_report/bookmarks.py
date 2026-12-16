# Bookmarks: every userBookmark in a drive (steering-wheel double-tap of CANCEL, or a screen tap), with what the van was doing.
# usage: bookmarks.py <route prefix> [<route prefix> ...]
# One line per bookmark: segment, minutes into the drive, speed, engaged / openpilot long, DEC mode and reason, the alert on
# screen, and for the 10 s before: min/max aEgo, brake or gas pressed, steering override.
# Also lists wheelBookmarkCount steps (selfdriveStateSP) with no userBookmark within 1 s: the double-tap was counted but the
# bookmark was lost.
import glob
import re
import sys
from collections import deque
from concurrent.futures import ProcessPoolExecutor

MPH = 2.237
WINDOW = 10.0  # s of carState before a bookmark that the context line summarises
MATCH = 1.0  # s: a wheel count step with a userBookmark this close is not lost


def seg_number(path):
  """Segment number of '<route>--<n>/rlog.zst', for either path separator. None if the path has no segment number."""
  m = re.search(r"--(\d+)[\\/]rlog\.zst$", path)
  return int(m.group(1)) if m else None


def rlog_files(prefix, globber=glob.glob):
  """Segment logs of one route in numeric segment order (segment 10 after segment 2)."""
  files = [f for f in globber(f"{prefix}--*/rlog.zst") if seg_number(f) is not None]
  return sorted(files, key=seg_number)


def read_seg(fn):
  """Events of one segment as (t, fields); fields["w"] names the message and fields["seg"] the segment."""
  from openpilot.tools.lib.logreader import LogReader  # lazy: the line-building logic is testable without the log tooling
  seg = seg_number(fn)
  out = []

  def add(t, w, **fields):
    out.append((t, {"w": w, "seg": seg, **fields}))

  try:
    for m in LogReader(fn):
      w = m.which()
      t = m.logMonoTime * 1e-9
      if w == "carState":
        cs = m.carState
        add(t, w, v=cs.vEgo, a=cs.aEgo, gas=cs.gasPressed, brake=cs.brakePressed, steer=cs.steeringPressed)
      elif w == "carControl":
        add(t, w, long=m.carControl.longActive)
      elif w == "selfdriveState":
        ss = m.selfdriveState
        add(t, w, enabled=ss.enabled, text1=ss.alertText1, text2=ss.alertText2)
      elif w == "longitudinalPlanSP":
        dec = m.longitudinalPlanSP.dec
        add(t, w, enabled=dec.enabled, active=dec.active, state=str(dec.state), reason=str(dec.reason))
      elif w == "selfdriveStateSP":
        add(t, w, count=m.selfdriveStateSP.wheelBookmarkCount)
      elif w == "userBookmark":
        add(t, w)
  except Exception as e:
    print(f"  ! {fn}: {type(e).__name__}: {e}"[:160])
  return out


def dec_text(dec):
  if dec is None:
    return "n/a"
  if not dec["enabled"]:
    return "off"
  if not dec["active"]:
    return "idle"
  return f"{dec['state']} ({dec['reason']})"


def alert_text(text1, text2):
  return " / ".join(x for x in (text1, text2) if x) or "none"


def before_window(cars, t):
  """Summary of the carState rows (t, aEgo, gas, brake, steer) in the WINDOW s up to t. None if there are none."""
  win = [c for c in cars if t - WINDOW <= c[0] <= t]
  if not win:
    return None
  return {"a_min": min(c[1] for c in win), "a_max": max(c[1] for c in win),
          "gas": any(c[2] for c in win), "brake": any(c[3] for c in win), "steer": any(c[4] for c in win)}


def analyze_events(events):
  """events: [(t, fields)] in time order, one route (see read_seg). Returns (bookmarks, lost): a dict per userBookmark and a
  dict per wheelBookmarkCount step that has no userBookmark within MATCH s."""
  if not events:
    return [], []
  t0 = events[0][0]
  v = None
  engaged = long_on = False
  text = ("", "")
  dec = None
  cars = deque()
  count = 0
  bookmarks, steps = [], []
  for t, f in events:
    w = f["w"]
    if w == "carState":
      v = f["v"]
      cars.append((t, f["a"], f["gas"], f["brake"], f["steer"]))
      while t - cars[0][0] > WINDOW:
        cars.popleft()
    elif w == "carControl":
      long_on = f["long"]
    elif w == "selfdriveState":
      engaged = f["enabled"]
      text = (f["text1"], f["text2"])
    elif w == "longitudinalPlanSP":
      dec = f
    elif w == "selfdriveStateSP":
      # as the UI: a changed, non-zero count is a new bookmark; selfdrived restarts each drive, so the count drops back to 0
      if f["count"] != count and f["count"] != 0:
        steps.append({"seg": f["seg"], "minutes": (t - t0) / 60, "t": t, "count": f["count"]})
      count = f["count"]
    elif w == "userBookmark":
      bookmarks.append({"seg": f["seg"], "minutes": (t - t0) / 60, "t": t, "mph": None if v is None else v * MPH,
                        "engaged": engaged, "long": long_on, "dec": dec_text(dec), "alert": alert_text(*text),
                        "before": before_window(cars, t)})
  lost = [s for s in steps if not any(abs(b["t"] - s["t"]) <= MATCH for b in bookmarks)]
  return bookmarks, lost


def yes_no(x):
  return "yes" if x else "no"


def format_bookmark(b):
  speed = "n/a" if b["mph"] is None else f"{b['mph']:.1f} mph"
  w = b["before"]
  if w is None:
    before = f"{WINDOW:.0f} s before: no carState"
  else:
    before = (f"{WINDOW:.0f} s before: aEgo {w['a_min']:.2f} to {w['a_max']:.2f} | brake {yes_no(w['brake'])} | " +
              f"gas {yes_no(w['gas'])} | steering override {yes_no(w['steer'])}")
  return (f"  bookmark seg {b['seg']} | {b['minutes']:.1f} min | {speed} | engaged {yes_no(b['engaged'])} | " +
          f"op long {yes_no(b['long'])} | DEC {b['dec']} | alert {b['alert']} | {before}")


def format_route(name, bookmarks, lost):
  lines = [f"=== {name}: bookmarks {len(bookmarks)}, lost wheel bookmarks {len(lost)}"]
  lines += [format_bookmark(b) for b in bookmarks] or ["  bookmarks: none"]
  for s in lost:
    lines.append(f"  lost wheel bookmark seg {s['seg']} | {s['minutes']:.1f} min | count {s['count']}, no userBookmark within {MATCH:.0f} s")
  return lines


def analyze(prefix):
  files = rlog_files(prefix)
  with ProcessPoolExecutor() as ex:
    events = [e for seg in ex.map(read_seg, files) for e in seg]
  events.sort(key=lambda e: e[0])
  return analyze_events(events)


def main():
  total, total_lost = 0, 0
  for prefix in sys.argv[1:]:
    bookmarks, lost = analyze(prefix)
    print("\n".join(format_route(prefix.rsplit("/", 1)[-1], bookmarks, lost)))
    total += len(bookmarks)
    total_lost += len(lost)
  print(f"\nTOTAL bookmarks {total}, lost wheel bookmarks {total_lost}")


if __name__ == "__main__":
  main()
