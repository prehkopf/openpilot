#!/usr/bin/env python3
# State of the upstream PRs README.md is waiting on (list: upstream_watch.json). Informational, like pin_check.py:
# prints one line per PR and always exits 0, also on network errors. No token or sign-in: unauthenticated GitHub REST reads.
# usage: watch_upstream.py [--list FILE]
# Lines: OK      PR still open (we are still waiting)
#        CHANGED PR merged or closed: read README 'Watching upstream' / 'Decided against' and decide
#        WARN    could not read the PR (network, rate limit, bad answer) or the list has a bad entry
import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

LIST = Path(__file__).resolve().parent / "upstream_watch.json"
TIMEOUT = 15


def fetch_pr(repo: str, number: int, urlopen=urllib.request.urlopen) -> dict:
  """GET one PR. All network access goes through `urlopen` so tests can pass a fake."""
  url = f"https://api.github.com/repos/{repo}/pulls/{number}"
  req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "rehkopfpilot-watch-upstream"})
  with urlopen(req, timeout=TIMEOUT) as r:
    data = json.load(r)
  if not isinstance(data, dict):
    raise ValueError("answer is not a JSON object")
  return data


def day(ts) -> str:
  return str(ts)[:10] if ts else "?"


def describe(pr: dict) -> tuple[str, str]:
  """(status, text) for a PR object from the API: OK while open, CHANGED once merged or closed."""
  state = pr.get("state")
  updated = day(pr.get("updated_at"))
  if state == "open":
    return "OK", f"open, last update {updated}"
  if state == "closed" and pr.get("merged_at"):
    return "CHANGED", f"merged {day(pr['merged_at'])}, last update {updated}"
  if state == "closed":
    return "CHANGED", f"closed without merge {day(pr.get('closed_at'))}, last update {updated}"
  raise ValueError(f"unexpected state {state!r}")


def why_failed(e: Exception) -> str:
  if isinstance(e, urllib.error.HTTPError):
    if e.code in (403, 429):
      return f"HTTP {e.code} (rate limit or blocked; unauthenticated reads are limited to 60 per hour)"
    return f"HTTP {e.code}"
  if isinstance(e, TimeoutError) or (isinstance(e, urllib.error.URLError) and isinstance(e.reason, TimeoutError)):
    return "timeout"
  if isinstance(e, urllib.error.URLError):
    return f"network error: {e.reason}"
  return f"{type(e).__name__}: {e}"


def check_entry(entry, urlopen) -> tuple[str, str]:
  """One list entry -> (status, line). Never raises."""
  if not isinstance(entry, dict):
    return "WARN", f"bad entry (not an object): {json.dumps(entry)[:80]}"
  repo, number, reason = entry.get("repo"), entry.get("pr"), entry.get("reason")
  if not isinstance(repo, str) or repo.count("/") != 1 or not isinstance(number, int) or isinstance(number, bool) or number < 1 \
     or not isinstance(reason, str) or not reason.strip():
    return "WARN", f"bad entry (needs repo 'owner/name', pr number and reason): {json.dumps(entry)[:120]}"
  name = f"{repo}#{number}"
  try:
    status, text = describe(fetch_pr(repo, number, urlopen))
  except Exception as e:
    return "WARN", f"{name}: could not read PR: {why_failed(e)}"
  return status, f"{name}: {text} - {reason.strip()}"


def load_list(path: Path):
  with open(path, encoding="utf-8") as f:
    data = json.load(f)
  prs = data.get("prs") if isinstance(data, dict) else None
  if not isinstance(prs, list):
    raise ValueError("expected an object with a 'prs' list")
  return prs


def main(argv=None, urlopen=urllib.request.urlopen, out=None) -> int:
  out = out or sys.stdout
  ap = argparse.ArgumentParser(description=__doc__)
  ap.add_argument("--list", type=Path, default=LIST)
  args = ap.parse_args(argv)
  try:
    entries = load_list(args.list)
  except Exception as e:
    print(f"WARN {args.list.name}: could not read the watch list: {type(e).__name__}: {e}", file=out)
    return 0
  for entry in entries:
    status, line = check_entry(entry, urlopen)
    print(f"{status:7s} {line}", file=out)
  return 0  # informational: never fails the run


if __name__ == "__main__":
  sys.exit(main())
