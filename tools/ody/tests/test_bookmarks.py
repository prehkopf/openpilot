import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "drive_report"))
import bookmarks as bm


def car(t, seg=0, v=10.0, a=0.0, gas=False, brake=False, steer=False):
  return (t, {"w": "carState", "seg": seg, "v": v, "a": a, "gas": gas, "brake": brake, "steer": steer})


def ctl(t, long=True, seg=0):
  return (t, {"w": "carControl", "seg": seg, "long": long})


def sd(t, enabled=True, text1="", text2="", seg=0):
  return (t, {"w": "selfdriveState", "seg": seg, "enabled": enabled, "text1": text1, "text2": text2})


def dec(t, enabled=True, active=True, state="acc", reason="none", seg=0):
  return (t, {"w": "longitudinalPlanSP", "seg": seg, "enabled": enabled, "active": active, "state": state, "reason": reason})


def count(t, n, seg=0):
  return (t, {"w": "selfdriveStateSP", "seg": seg, "count": n})


def mark(t, seg=0):
  return (t, {"w": "userBookmark", "seg": seg})


class TestSegNumber(unittest.TestCase):
  def test_both_separators(self):
    self.assertEqual(bm.seg_number("rlogs/00000008--83edc4fea4--12/rlog.zst"), 12)
    self.assertEqual(bm.seg_number("C:\\rlogs\\00000008--83edc4fea4--7\\rlog.zst"), 7)

  def test_no_segment(self):
    self.assertIsNone(bm.seg_number("rlogs/00000008--83edc4fea4--x/rlog.zst"))
    self.assertIsNone(bm.seg_number("rlogs/00000008--83edc4fea4--3/qlog.zst"))

  def test_files_in_numeric_order(self):
    names = [f"r/a--b--{n}/rlog.zst" for n in (10, 2, 0, 1)] + ["r/a--b--junk/rlog.zst"]
    got = bm.rlog_files("r/a--b", globber=lambda pattern: names)
    self.assertEqual([bm.seg_number(f) for f in got], [0, 1, 2, 10])

  def test_glob_pattern(self):
    seen = []
    bm.rlog_files("rlogs/route", globber=lambda pattern: seen.append(pattern) or [])
    self.assertEqual(seen, ["rlogs/route--*/rlog.zst"])


class TestBookmarks(unittest.TestCase):
  def two_bookmarks(self):
    return [
      car(100.0, v=20.0, a=0.5), ctl(100.0, long=True), sd(100.0, enabled=True),
      dec(100.0, state="blended", reason="stopAhead"),
      car(101.0, a=-1.2, brake=True), car(110.0, v=11.176, a=0.3, steer=True),
      sd(110.5, enabled=True, text1="Take Control", text2="Lead too close"),
      mark(111.0, seg=0),
      # second bookmark, 3 minutes later in segment 3, nothing engaged, no pedals; the first drive's carState is out of the window
      car(280.0, seg=2, v=0.0, a=0.1), ctl(280.0, long=False, seg=2), sd(280.0, enabled=False, seg=2),
      dec(280.0, enabled=False, seg=2),
      mark(281.0, seg=3),
    ]

  def test_two_bookmarks(self):
    marks, lost = bm.analyze_events(self.two_bookmarks())
    self.assertEqual(lost, [])
    self.assertEqual([b["seg"] for b in marks], [0, 3])
    a, b = marks
    self.assertAlmostEqual(a["minutes"], 11.0 / 60)
    self.assertAlmostEqual(b["minutes"], 181.0 / 60)
    self.assertAlmostEqual(a["mph"], 11.176 * 2.237)
    self.assertTrue(a["engaged"])
    self.assertTrue(a["long"])
    self.assertEqual(a["dec"], "blended (stopAhead)")
    self.assertEqual(a["alert"], "Take Control / Lead too close")
    self.assertEqual(a["before"], {"a_min": -1.2, "a_max": 0.3, "gas": False, "brake": True, "steer": True})
    self.assertFalse(b["engaged"])
    self.assertFalse(b["long"])
    self.assertEqual(b["dec"], "off")
    self.assertEqual(b["alert"], "none")
    self.assertEqual(b["before"], {"a_min": 0.1, "a_max": 0.1, "gas": False, "brake": False, "steer": False})

  def test_window_is_ten_seconds(self):
    ev = [car(0.0, a=-3.0, gas=True), car(1.0, a=0.2), mark(10.5)]
    marks, _ = bm.analyze_events(ev)
    # the carState at 0.0 s is 10.5 s before the bookmark: outside the window
    self.assertEqual(marks[0]["before"], {"a_min": 0.2, "a_max": 0.2, "gas": False, "brake": False, "steer": False})

  def test_no_context_yet(self):
    marks, _ = bm.analyze_events([mark(5.0)])
    self.assertIsNone(marks[0]["mph"])
    self.assertIsNone(marks[0]["before"])
    self.assertEqual(marks[0]["dec"], "n/a")
    line = bm.format_bookmark(marks[0])
    self.assertIn("n/a", line)
    self.assertIn("no carState", line)

  def test_dec_states(self):
    self.assertEqual(bm.dec_text(None), "n/a")
    self.assertEqual(bm.dec_text({"enabled": False, "active": True, "state": "acc", "reason": "none"}), "off")
    self.assertEqual(bm.dec_text({"enabled": True, "active": False, "state": "acc", "reason": "none"}), "idle")

  def test_line_has_the_context(self):
    marks, lost = bm.analyze_events(self.two_bookmarks())
    lines = bm.format_route("route8", marks, lost)
    self.assertEqual(lines[0], "=== route8: bookmarks 2, lost wheel bookmarks 0")
    self.assertEqual(len(lines), 3)
    first = lines[1]
    for part in ("seg 0", "0.2 min", "25.0 mph", "engaged yes", "op long yes", "DEC blended (stopAhead)",
                 "alert Take Control / Lead too close", "aEgo -1.20 to 0.30", "brake yes", "gas no", "steering override yes"):
      self.assertIn(part, first)
    self.assertIn("seg 3", lines[2])
    self.assertIn("3.0 min", lines[2])

  def test_none_line(self):
    marks, lost = bm.analyze_events([car(1.0), car(2.0), count(2.0, 0)])
    self.assertEqual((marks, lost), ([], []))
    self.assertEqual(bm.format_route("r", marks, lost), ["=== r: bookmarks 0, lost wheel bookmarks 0", "  bookmarks: none"])
    self.assertEqual(bm.analyze_events([]), ([], []))


class TestLostBookmarks(unittest.TestCase):
  def test_step_without_bookmark_is_lost(self):
    ev = [car(10.0), count(10.0, 0), count(30.0, 1, seg=1), car(40.0)]
    marks, lost = bm.analyze_events(ev)
    self.assertEqual(marks, [])
    self.assertEqual(len(lost), 1)
    self.assertEqual((lost[0]["seg"], lost[0]["count"]), (1, 1))
    lines = bm.format_route("r", marks, lost)
    self.assertEqual(lines[0], "=== r: bookmarks 0, lost wheel bookmarks 1")
    self.assertIn("lost wheel bookmark seg 1", lines[-1])

  def test_step_with_bookmark_within_a_second_is_kept(self):
    ev = [car(10.0), count(10.0, 0), count(20.0, 1), mark(20.4), count(40.0, 2), mark(41.5)]
    marks, lost = bm.analyze_events(ev)
    self.assertEqual(len(marks), 2)
    # the second bookmark is 1.5 s after its step
    self.assertEqual([s["count"] for s in lost], [2])

  def test_count_drop_to_zero_is_not_a_step(self):
    ev = [count(1.0, 0), count(2.0, 1), mark(2.1), count(3.0, 0), count(4.0, 1), mark(4.2)]
    marks, lost = bm.analyze_events(ev)
    self.assertEqual(len(marks), 2)
    self.assertEqual(lost, [])

  def test_screen_tap_bookmark_has_no_step_and_is_not_lost(self):
    marks, lost = bm.analyze_events([car(1.0), mark(2.0)])
    self.assertEqual(len(marks), 1)
    self.assertEqual(lost, [])


if __name__ == "__main__":
  unittest.main()
