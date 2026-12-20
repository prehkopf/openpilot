#!/usr/bin/env bash
# A/B process replay of the Honda routes: a base commit (default: the sunnypilot master this fork tracks)
# against the current checkout. Every difference should trace to a deliberate MVL or brikowski change.
# usage: replay_ab.sh [base ref or sha] [base dir]    run from a built checkout (see build_pc.sh)
set -eo pipefail
export PATH="$HOME/.local/bin:$PATH"
HERE=$(git rev-parse --show-toplevel)
BASE_DIR=${2:-$HOME/spbase}
git -C "$HERE" fetch -q https://github.com/sunnypilot/sunnypilot.git "${1:-master}"
BASE=$(git -C "$HERE" rev-parse FETCH_HEAD)
echo "base $BASE"
[ -d "$BASE_DIR" ] || git -C "$HERE" worktree add -f --detach "$BASE_DIR" "$BASE"
cd "$BASE_DIR"
BASE_DIR=$PWD
git checkout -q --detach "$BASE"
git submodule update --init --recursive --jobs 8 >/dev/null 2>&1
git lfs pull
uv sync --frozen --all-extras -q
source .venv/bin/activate
# prepush exports the candidate checkout; each replay must import its own tree.
export PYTHONPATH="$BASE_DIR"
scons -j"$(nproc)" > "$BASE_DIR/scons.log" 2>&1 || { tail -40 "$BASE_DIR/scons.log"; exit 1; }
cd openpilot/selfdrive/test/process_replay
rm -f fakedata/*_"$BASE".zst
# the base compares against sunnypilot's CI refs, so its exit status is not used; replay_ab_verdict.py checks that its logs exist
python test_processes.py -j 8 --whitelist-cars HONDA HONDA2 > "$BASE_DIR/replay.log" 2>&1 || true
deactivate

PR="$HERE/openpilot/selfdrive/test/process_replay"
NEW=$(git -C "$HERE" rev-parse HEAD)
mkdir -p "$PR/fakedata"
# this build's logs from an earlier run must not count
rm -f "$PR"/fakedata/*_"$NEW".zst
cp fakedata/*_"$BASE".zst "$PR/fakedata/" || echo "no base logs were written: see $BASE_DIR/replay.log"
cd "$HERE" && source .venv/bin/activate
export PYTHONPATH="$HERE"
echo "$BASE" > "$PR/ref_commit"
cd "$PR"
rm -f diff.txt
python test_processes.py -j 8 --whitelist-cars HONDA HONDA2 2>&1 | grep -v "^progress" | tail -150 || echo "test_processes.py exited non-zero (it also fails on expected differences); the verdict below decides"
echo "===== diff.txt ====="
if [ -f diff.txt ]; then head -300 diff.txt; else echo "no diff.txt: test_processes.py stopped before writing it"; fi
rm -f ref_commit
echo "===== verdict ====="
python "$HERE/tools/ody/replay_ab_verdict.py" --fakedata "$PR/fakedata" --base "$BASE" --new "$NEW"
