#!/usr/bin/env python3
# Every submodule pin must be on its .gitmodules remote: a device update runs
# `git submodule sync` + `git submodule update --init --recursive` against those URLs, so one
# unpushed commit (usually opendbc) breaks every update. Fails (exit 1) when a pin is missing.
# usage: pins_pushed.py ROOT [--target BRANCH]
# Output lines start with OK   / WARN / FAIL / info . stdlib only (prepush runs it with python -I).
import argparse
import os
import subprocess
import sys
import tempfile

OPENDBC = "opendbc_repo"
ENV = dict(os.environ)
ENV["GIT_TERMINAL_PROMPT"] = "0"


def git(*args, cwd=None, timeout=60):
  try:
    return subprocess.run(["git", "-c", "protocol.version=2", *args], cwd=cwd, capture_output=True, text=True,
                          env=ENV, timeout=timeout)
  except subprocess.TimeoutExpired:
    return subprocess.CompletedProcess(args, 1, "", "timeout")


def read_submodules(root):
  proc = git("config", "-f", ".gitmodules", "--get-regexp", r"^submodule\.", cwd=root)
  mods = {}
  for line in proc.stdout.splitlines():
    if " " not in line:
      continue
    key, value = line.split(" ", 1)
    name, field = key[len("submodule."):].rsplit(".", 1)
    mods.setdefault(name, {})[field] = value.strip()
  return mods


def repo_name(url):
  u = url.rstrip("/")
  if u.endswith(".git"):
    u = u[:-4]
  u = u.rstrip("/")
  return "/".join(u.split("/")[-2:])


def main():
  ap = argparse.ArgumentParser()
  ap.add_argument("root")
  ap.add_argument("--target", default="")
  args = ap.parse_args()
  root, target = args.root, args.target or ""
  failed = False

  for mod in read_submodules(root).values():
    path, url, branch = mod.get("path"), mod.get("url"), mod.get("branch")
    if not path or not url:
      continue
    proc = git("rev-parse", f"HEAD:{path}", cwd=root)
    sha = proc.stdout.strip()
    if proc.returncode != 0 or not sha:
      print(f"WARN {path}: no pin at HEAD")
      continue
    if git("ls-remote", "--heads", url, timeout=60).returncode != 0:
      print(f"WARN {path}: could not reach {url}, pin {sha} not checked")
      continue

    # a fresh repo is needed: fetching into the existing checkout can skip the network when the object is already local
    found = False
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
      git("init", "-q", "--bare", tmp)
      found = (git("-C", tmp, "fetch", "-q", "--no-tags", "--depth=1", "--filter=tree:0", url, sha, timeout=180).returncode == 0
               and git("-C", tmp, "cat-file", "-e", f"{sha}^{{commit}}").returncode == 0)
    if found:
      print(f"OK   {path} {sha[:12]} is on {url}")
    else:
      print(f"FAIL {path}: pinned commit {sha} is not on {url}: push {repo_name(url)} first")
      failed = True

    if branch and target and branch != target:
      print(f"WARN {path}: .gitmodules branch={branch} differs from --target {target}")

    if path == OPENDBC and target and found:
      out = git("ls-remote", url, f"refs/heads/{target}", timeout=60)
      if not out.stdout.strip():
        print(f"WARN {OPENDBC}: {url} has no branch {target}")
      else:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp2:
          git("init", "-q", "--bare", tmp2)
          ok = (git("-C", tmp2, "fetch", "-q", "--no-tags", "--filter=tree:0", url, f"refs/heads/{target}", timeout=180).returncode == 0
                and git("-C", tmp2, "merge-base", "--is-ancestor", sha, "FETCH_HEAD").returncode == 0)
        if not ok:
          print(f"WARN {OPENDBC}: pin {sha[:12]} is not on {repo_name(url)} branch {target}")

  if not target:
    print("info no --target, branch checks skipped")
  return 1 if failed else 0


if __name__ == "__main__":
  sys.exit(main())
