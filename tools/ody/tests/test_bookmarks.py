import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "drive_report"))
import bookmarks as bm


def make_samples(t_start, t_end, seg_of=lambda t: 0, **over):
  """Samples at 10 Hz from t_start to t_end; over values may be constants or functions of t."""
  base = {"v": 10.0, "a": 0.0, "brake": False, "gas": False, "steer": False, "enabled": False, "long": False,
          "dec_state": "acc", "dec_reason": "none", "alert": ""}
  out = []
  for i in range(int(round((t_end - t_start) * 10)) + 1):
    t = round(t_start + i / 10, 3)
    f = dict(base, seg=seg_of(t))
    for k, v in over.items():
      f[k] = v(t) if callable(v) else v
    out.append((t, f))
  return out


class TestBookmarks(unittest.TestCase):
  def test_two_bookmarks(self):
    samples = make_samples(0, 180, seg_of=lambda t: min(int(t // 60), 2),
                           brake=lambda t: abs(t - 145) < 0.05,
                           enabled=lambda t: t >= 100, long=lambda t: t >= 100,
                           dec_state=lambda t: "blended" if t >= 150 else "acc",
                           dec_reason=lambda t: "stopAhead" if t >= 150 else "none",
                           alert=lambda t: "Bookmark Saved" if t >= 150 else "")
    lines = bm.bookmark_lines("r", samples, [(30.0, {"seg": 0}), (150.0, {"seg": 2})], [])
    self.assertEqual(len(lines), 3)
    self.assertIn("lost wheel bookmarks 0", lines[0])
    self.assertIn("seg 0", lines[1])
    self.assertIn("0.50 min", lines[1])
    for s in ("seg 2", "2.50 min", "engaged Y", "op long Y", "DEC blended/stopAhead", '"Bookmark Saved"', "brake Y"):
      self.assertIn(s, lines[2])
    self.assertIn("steer override N", lines[1])
    self.assertIn("steer override N", lines[2])

  def test_aego_range(self):
    samples = make_samples(0, 60, a=lambda t: -1.5 if t == 45 else (0.8 if t == 48 else 0.0))
    lines = bm.bookmark_lines("r", samples, [(50.0, {"seg": 0})], [])
    self.assertIn("-1.50.. 0.80", lines[1])

  def test_lost_wheel_bookmark(self):
    samples = make_samples(0, 120)
    wheel = [(0.0, {"seg": 0, "count": 0}), (40.0, {"seg": 0, "count": 1}), (90.0, {"seg": 1, "count": 2})]
    lines = bm.bookmark_lines("r", samples, [(40.3, {"seg": 0})], wheel)
    lost = [x for x in lines if "lost wheel bookmark " in x]
    self.assertEqual(len(lost), 1)
    self.assertIn("1.50 min", lost[0])
    self.assertIn("count 2", lost[0])
    self.assertIn("lost wheel bookmarks 1", lines[0])

  def test_none(self):
    lines = bm.bookmark_lines("r", make_samples(0, 20), [], [(0.0, {"seg": 0, "count": 0})])
    self.assertTrue(any(x.startswith("  none: no userBookmark") for x in lines))
    bm.bookmark_lines("r", [], [], [])

  def test_seg_number(self):
    self.assertEqual(bm.seg_number("a/00000008--83edc4fea4--10/rlog.zst"), 10)
    self.assertEqual(bm.seg_number("a\\00000008--83edc4fea4--10\\rlog.zst"), 10)
    paths = [f"a/00000008--83edc4fea4--{n}/rlog.zst" for n in (2, 10, 1)]
    self.assertEqual([bm.seg_number(p) for p in sorted(paths, key=bm.seg_number)], [1, 2, 10])


if __name__ == "__main__":
  unittest.main()
