# Unit tests for label_fit.py: python -I tools/ody/checks/test_label_fit.py
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # -I drops the script dir from sys.path
from label_fit import check_label


def measure(t):
  return (len(t) * 30, 74)


def check(lines, **kw):
  args = {"card_w": 402, "card_h": 180, "pad_x": 40, "pad_y": 23, "width_hint": 322, "line_height": 0.81, "top_aligned": False, "icon_w": 64, "icon_h": 64}
  args.update(kw)
  return check_label(lines, measure, **args)


class TestLabelFit(unittest.TestCase):
  def test_single_bottom_line_fits(self):
    self.assertEqual(check(["a" * 10]), [])

  def test_screen_and_alerts_fits(self):
    self.assertEqual(check(["screen", "& alerts"]), [])

  def test_first_line_runs_into_icon(self):
    res = check(["a" * 10, "b"])
    self.assertEqual(len(res), 1)
    n, line, over, reason = res[0]
    self.assertEqual((n, line, over), (1, "a" * 10, 32))
    self.assertIn("icon", reason)

  def test_three_lines_cut(self):
    res = check(["a", "b", "c"])
    self.assertEqual(len(res), 1)
    self.assertEqual(res[0][0], 2)
    self.assertIn("cut", res[0][3])

  def test_no_icon_no_problem(self):
    self.assertEqual(check(["a" * 10, "b"], icon_w=0, icon_h=0), [])

  def test_top_aligned_first_line_checked(self):
    res = check(["a" * 10], top_aligned=True)
    self.assertEqual(len(res), 1)
    self.assertEqual(res[0][2], 32)
    self.assertIn("icon", res[0][3])


unittest.main()
