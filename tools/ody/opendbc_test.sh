#!/usr/bin/env bash
# Run opendbc's full suite (lint, safety C tests, MISRA, car tests incl. test_odyssey_port.py) on a branch of
# prehkopf/opendbc, in a standalone Linux clone. Needs the compiled safety library, so Linux/WSL only.
# usage: opendbc_test.sh [branch] [dir]     defaults: ody-next ~/opendbc
#        opendbc_test.sh --gitlink dir    tests the calling checkout's exact pin in a new clone
set -e
SHIM="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/opendbc_shim"
export PATH="$HOME/.local/bin:$PATH"

if [ "${1:-}" = "--gitlink" ]; then
  DIR=${2:?pass a new directory for the pinned opendbc clone}
  if [ -e "$DIR" ] || [ -L "$DIR" ]; then
    echo "Pinned opendbc checkout path already exists: $DIR" >&2
    exit 2
  fi
  ROOT=$(git rev-parse --show-toplevel)
  PIN=$(git -C "$ROOT" rev-parse HEAD:opendbc_repo)
  SUBMODULE="$ROOT/opendbc_repo"
  git -C "$SUBMODULE" cat-file -e "$PIN^{commit}"
  git clone --no-hardlinks --no-checkout -- "$SUBMODULE" "$DIR"
  git -C "$DIR" checkout -q --detach "$PIN"
else
  BRANCH=${1:-ody-next}
  DIR=${2:-$HOME/opendbc}
  [ -d "$DIR" ] || git clone https://github.com/prehkopf/opendbc.git "$DIR"
  git -C "$DIR" fetch -q origin "$BRANCH"
  git -C "$DIR" checkout -q -f -B "$BRANCH" "origin/$BRANCH"
fi

cd "$DIR"
unset VIRTUAL_ENV
source ./setup.sh
echo "$SHIM" > "$(ls -d .venv/lib/python3*/site-packages)/op_shim.pth"
git log --oneline -1
status=0
./test.sh > test.log 2>&1 || status=$?
grep -E "^Ran|^FAILED|^OK|All good|passed|failed" test.log | tail -8
if [ "$status" -ne 0 ]; then
  echo "test.sh failed (exit $status). Log: $PWD/test.log" >&2
fi
exit "$status"
