"""watch_upstream.py: open, merged and closed PRs give OK / CHANGED lines; HTTP 403 and a timeout give WARN; always exit 0. No network."""
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "tools" / "ody"))
import watch_upstream as wu


class FakeResp(io.BytesIO):
  def __enter__(self):
    return self

  def __exit__(self, *a):
    self.close()


def pr_json(state, merged_at=None, closed_at=None, updated_at="2026-12-10T08:00:00Z"):
  return {"state": state, "merged_at": merged_at, "closed_at": closed_at, "updated_at": updated_at}


class FakeNet:
  """urlopen stand-in: maps 'owner/name#N' to a body (bytes), or an exception to raise. Records calls."""
  def __init__(self, answers):
    self.answers = answers
    self.calls = []

  def __call__(self, req, timeout=None):
    url = req.full_url
    self.calls.append((url, timeout, dict(req.header_items())))
    _, _, rest = url.partition("/repos/")
    repo, _, num = rest.partition("/pulls/")
    ans = self.answers[f"{repo}#{num}"]
    if isinstance(ans, Exception):
      raise ans
    return FakeResp(ans if isinstance(ans, bytes) else json.dumps(ans).encode())


def entry(repo="commaai/opendbc", pr=3165, reason="why we wait"):
  return {"repo": repo, "pr": pr, "reason": reason}


def run(entries, answers):
  """Write a list file, run main with a fake urlopen. Returns (exit code, output lines, fake)."""
  net = FakeNet(answers)
  out = io.StringIO()
  with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
    p = Path(d) / "list.json"
    p.write_text(json.dumps({"prs": entries}))
    rc = wu.main(["--list", str(p)], urlopen=net, out=out)
  return rc, out.getvalue().splitlines(), net


class TestWatchUpstream(unittest.TestCase):
  def test_open_is_ok(self):
    rc, lines, net = run([entry()], {"commaai/opendbc#3165": pr_json("open")})
    self.assertEqual(rc, 0)
    self.assertEqual(lines, ["OK      commaai/opendbc#3165: open, last update 2026-12-10 - why we wait"])
    url, timeout, headers = net.calls[0]
    self.assertEqual(url, "https://api.github.com/repos/commaai/opendbc/pulls/3165")
    self.assertTrue(timeout)
    self.assertFalse({k.lower() for k in headers} & {"authorization", "cookie"})  # no token, no sign-in

  def test_merged_is_changed(self):
    rc, lines, _ = run([entry()], {"commaai/opendbc#3165": pr_json("closed", merged_at="2026-12-12T01:02:03Z", closed_at="2026-12-12T01:02:03Z")})
    self.assertEqual(rc, 0)
    self.assertEqual(lines, ["CHANGED commaai/opendbc#3165: merged 2026-12-12, last update 2026-12-10 - why we wait"])

  def test_closed_without_merge_is_changed(self):
    rc, lines, _ = run([entry()], {"commaai/opendbc#3165": pr_json("closed", closed_at="2026-12-11T09:00:00Z")})
    self.assertEqual(rc, 0)
    self.assertEqual(lines, ["CHANGED commaai/opendbc#3165: closed without merge 2026-12-11, last update 2026-12-10 - why we wait"])

  def test_http_403_warns_and_exits_zero(self):
    err = urllib.error.HTTPError("u", 403, "rate limit exceeded", {}, None)
    rc, lines, _ = run([entry()], {"commaai/opendbc#3165": err})
    self.assertEqual(rc, 0)
    self.assertEqual(len(lines), 1)
    self.assertTrue(lines[0].startswith("WARN"))
    self.assertIn("HTTP 403", lines[0])

  def test_timeout_warns_and_exits_zero(self):
    for exc in (TimeoutError("timed out"), urllib.error.URLError(TimeoutError("timed out"))):
      rc, lines, _ = run([entry()], {"commaai/opendbc#3165": exc})
      self.assertEqual(rc, 0)
      self.assertTrue(lines[0].startswith("WARN"))
      self.assertIn("timeout", lines[0])

  def test_network_down_and_404_warn(self):
    rc, lines, _ = run([entry(), entry(pr=7)], {"commaai/opendbc#3165": urllib.error.URLError("no route"),
                                                 "commaai/opendbc#7": urllib.error.HTTPError("u", 404, "nf", {}, None)})
    self.assertEqual(rc, 0)
    self.assertTrue(all(line.startswith("WARN") for line in lines))
    self.assertIn("HTTP 404", lines[1])

  def test_garbage_answer_warns(self):
    for body in (b"<html>nope</html>", b"[1, 2]", json.dumps({"state": "weird"}).encode()):
      rc, lines, _ = run([entry()], {"commaai/opendbc#3165": body})
      self.assertEqual(rc, 0)
      self.assertTrue(lines[0].startswith("WARN"), lines)

  def test_bad_entries_reported_and_rest_still_checked(self):
    bad = [None, "text", {"repo": "commaai/opendbc"}, {"repo": "nope", "pr": 1, "reason": "x"},
           {"repo": "a/b", "pr": "12", "reason": "x"}, {"repo": "a/b", "pr": True, "reason": "x"}, {"repo": "a/b", "pr": 5, "reason": " "}]
    rc, lines, net = run(bad + [entry()], {"commaai/opendbc#3165": pr_json("open")})
    self.assertEqual(rc, 0)
    self.assertEqual(len(lines), len(bad) + 1)
    self.assertTrue(all(line.startswith("WARN") and "bad entry" in line for line in lines[:-1]), lines)
    self.assertTrue(lines[-1].startswith("OK"))
    self.assertEqual(len(net.calls), 1)  # bad entries never reach the network

  def test_bad_or_missing_list_warns_and_exits_zero(self):
    out = io.StringIO()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
      p = Path(d) / "list.json"
      for text in (None, "{not json", "[]", json.dumps({"prs": "x"})):
        if text is not None:
          p.write_text(text)
        self.assertEqual(wu.main(["--list", str(p)], urlopen=FakeNet({}), out=out), 0)
    lines = out.getvalue().splitlines()
    self.assertEqual(len(lines), 4)
    self.assertTrue(all(line.startswith("WARN") for line in lines))

  def test_shipped_list_is_valid_and_covers_readme_prs(self):
    entries = wu.load_list(wu.LIST)
    got = {(e["repo"], e["pr"]) for e in entries}
    self.assertEqual(got, {("commaai/opendbc", 3165), ("commaai/openpilot", 39105), ("commaai/openpilot", 39108),
                           ("sunnypilot/sunnypilot", 1767), ("sunnypilot/sunnypilot", 2049)})
    net = FakeNet({f"{e['repo']}#{e['pr']}": pr_json("open") for e in entries})
    for e in entries:
      status, _ = wu.check_entry(e, net)
      self.assertEqual(status, "OK")


if __name__ == "__main__":
  unittest.main()
