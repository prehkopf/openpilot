#!/usr/bin/env bash
# A/B process replay of the Honda routes: a base commit (default: SP_BASE below, the last sunnypilot master before
# comma 0.11.3) against the current checkout. Every difference should trace to a deliberate MVL or brikowski change.
# The base is pinned: sunnypilot master now carries 0.11.3 (no DEC, new card API) and its own replay crashes here.
# usage: replay_ab.sh [base ref or sha] [base dir]    run from a built checkout (see build_pc.sh)
# When no base directory is supplied, create a fresh one under the temporary directory.
set -eo pipefail
export PATH="$HOME/.local/bin:$PATH"
HERE=$(git rev-parse --show-toplevel)
BASE_DIR=${2:-$(mktemp -d)/reference}
SP_BASE=27c132984df60e9ef42ebd1a805738b8c851356f  # sunnypilot master 2026-10-16
REF=${1:-$SP_BASE}
if ! BASE=$(git -C "$HERE" rev-parse -q --verify "$REF^{commit}"); then
  git -C "$HERE" fetch -q https://github.com/sunnypilot/sunnypilot.git "$REF"
  BASE=$(git -C "$HERE" rev-parse FETCH_HEAD)
fi
echo "base $BASE"
if [ ! -e "$BASE_DIR" ]; then
  git -C "$HERE" worktree add --detach "$BASE_DIR" "$BASE"
fi
BASE_DIR=$(cd "$BASE_DIR" && pwd -P)
if [ "$BASE_DIR" = "$HERE" ] || [ "$(git -C "$BASE_DIR" rev-parse --show-toplevel)" != "$BASE_DIR" ] ||
   [ "$(git -C "$BASE_DIR" rev-parse HEAD)" != "$BASE" ] || ! git -C "$BASE_DIR" diff --quiet HEAD; then
  echo "Expected a clean, separate replay checkout at $BASE: $BASE_DIR" >&2
  exit 2
fi
echo "Reference logs: $BASE_DIR"
use_local_reference() {
  if ! (set -o noclobber; printf '%s\n' "$BASE" > ref_commit); then
    echo "Replay reference already exists: $PWD/ref_commit" >&2
    exit 2
  fi
  trap 'rm -f -- ref_commit' EXIT
}

(
  cd "$BASE_DIR"
  unset VIRTUAL_ENV
  export PYTHONPATH="$BASE_DIR"
  git submodule update --init --recursive --jobs 8
  git lfs pull
  uv sync --frozen --all-extras -q
  source .venv/bin/activate
  scons -j"$(nproc)" > "$BASE_DIR/scons.log" 2>&1 || { result=$?; tail -40 "$BASE_DIR/scons.log"; exit "$result"; }
  cd openpilot/selfdrive/test/process_replay
  if [ -e ref_commit ] || [ -L ref_commit ]; then
    echo "Expected an unused reference path: $PWD/ref_commit" >&2
    exit 2
  fi
  result=0
  python test_processes.py -j 8 --whitelist-cars HONDA HONDA2 > "$BASE_DIR/replay.log" 2>&1 || result=$?
  if [ "$result" -ne 0 ]; then
    if [ "$result" -ne 1 ] || ! grep -Fxq 'TEST FAILED' "$BASE_DIR/replay.log"; then
      tail -40 "$BASE_DIR/replay.log"
      exit "$result"
    fi
    echo "Reference generation finished with upstream CI differences. Checking against the pinned checkout's own logs."
  fi
  use_local_reference
  python test_processes.py -j 8 --whitelist-cars HONDA HONDA2 > "$BASE_DIR/replay-repeat.log" 2>&1 ||
    { result=$?; tail -40 "$BASE_DIR/replay-repeat.log"; exit "$result"; }
)

PR="$HERE/openpilot/selfdrive/test/process_replay"
(
  cd "$PR"
  use_local_reference
  mkdir -p fakedata
  for reference in "$BASE_DIR/openpilot/selfdrive/test/process_replay/fakedata/"*_"$BASE".zst; do
    if [ ! -s "$reference" ]; then
      echo "Missing generated reference: $reference" >&2
      exit 1
    fi
    target="fakedata/${reference##*/}"
    if [ -e "$target" ] || [ -L "$target" ]; then
      cmp -- "$reference" "$target"
    else
      cp -- "$reference" "$target"
    fi
  done
  export PYTHONPATH="$HERE"
  source "$HERE/.venv/bin/activate"
  result=0
  python test_processes.py -j 8 --whitelist-cars HONDA HONDA2 > "$BASE_DIR/candidate-replay.log" 2>&1 || result=$?
  tail -150 "$BASE_DIR/candidate-replay.log"
  exit "$result"
)
