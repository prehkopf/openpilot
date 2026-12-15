#!/usr/bin/env bash
# Run in the approved PC build environment on LEGIONLAPTOP.
set -euo pipefail

FORK_COMMIT=a8522a1463ddb8236a3ca867e056b7043fd79e31
STOCK_COMMIT=8773a6b3f7a92479638e2e97829a10d067f61e27
MODEL_DIR=openpilot/selfdrive/modeld/models

error() {
  printf '%s\n' "$*" >&2
}

checkout_root() {
  local dir top
  dir=$(realpath -e -- "$1") || return 1
  top=$(git -C "$dir" rev-parse --show-toplevel) || return 1
  if [[ "$top" != "$dir" ]]; then
    error "Pass the checkout root: $dir"
    return 1
  fi
  printf '%s\n' "$dir"
}

check_pin() {
  local root=$1 expected=$2 head status submodules
  head=$(git -C "$root" rev-parse --verify HEAD) || return 1
  printf 'Checkout %s at %s\n' "$root" "$head"
  if [[ "$head" != "$expected" ]]; then
    error "Expected $expected in $root"
    return 1
  fi
  submodules=$(git -C "$root" submodule status --recursive) || return 1
  printf 'Submodule revisions\n%s\n' "$submodules"
  if [[ -z "$submodules" ]] || grep -q '^[+U-]' <<< "$submodules"; then
    error "Initialize all submodules at their pinned revisions in $root"
    return 1
  fi
  status=$(git -C "$root" status --porcelain --untracked-files=no --ignore-submodules=none) || return 1
  if [[ -n "$status" ]]; then
    error "Tracked changes in $root"
    return 1
  fi
  git -C "$root" submodule foreach --quiet --recursive \
    'status=$(git status --porcelain --untracked-files=no --ignore-submodules=none) && test -z "$status"' || return 1
}

check_model_inputs() {
  local root=$1 relative pointer oid actual
  for relative in "$MODEL_DIR/driving_supercombo.onnx" "$MODEL_DIR/dmonitoring_model.onnx"; do
    pointer=$(git -C "$root" show "HEAD:$relative") || return 1
    oid=$(awk '/^oid sha256:/ {print substr($2, 8)}' <<< "$pointer")
    if [[ ! "$oid" =~ ^[[:xdigit:]]{64}$ || ! -f "$root/$relative" ]]; then
      error "Missing model input or LFS pin: $relative"
      return 1
    fi
    actual=$(sha256sum -- "$root/$relative") || return 1
    if [[ ${actual%% *} != "$oid" ]]; then
      error "Model input differs from pinned LFS content: $relative"
      return 1
    fi
    printf '%s  %s\n' "$oid" "$relative"
  done
}

preflight() (
  local root=$1 expected=$2
  check_pin "$root" "$expected" || return 1
  check_model_inputs "$root" || return 1
  if [[ ! -x "$root/.venv/bin/python" || ! -x "$root/.venv/bin/scons" ]]; then
    error "Prepare this checkout's Python environment and SCons first: $root"
    return 1
  fi
  if [[ -e "$root/prebuilt" ]]; then
    error "Expected a source build checkout, found prebuilt marker in $root"
    return 1
  fi
  "$root/.venv/bin/python" -I - <<'PY'
from ctypes.util import find_library
import sys

if not (3, 12, 3) <= sys.version_info[:3] < (3, 13):
  sys.exit("Requires Python 3.12.3 or newer in 3.12")
if not find_library("LLVM"):
  sys.exit("SCons would skip model compilation without libLLVM")
PY
)

build() (
  local label=$1 root=$2 expected=$3
  cd -- "$root" || return 1
  check_pin "$root" "$expected" || return 1
  check_model_inputs "$root" || return 1
  unset SKIP_TINYGRAD_COMPILE
  export PATH="$root/.venv/bin:$PATH" VIRTUAL_ENV="$root/.venv" PYTHONPATH="$root"
  python --version || return 1
  scons -j "$jobs" || return "$?"
  sha256sum -- \
    "$MODEL_DIR/driving_tinygrad.pkl" "$MODEL_DIR/dmonitoring_model_tinygrad.pkl" \
    "$MODEL_DIR/driving_warp_1344x760_tinygrad.pkl" "$MODEL_DIR/driving_warp_1928x1208_tinygrad.pkl" \
    "$MODEL_DIR/dm_warp_1344x760_tinygrad.pkl" "$MODEL_DIR/dm_warp_1928x1208_tinygrad.pkl" || return 1
  if [[ "$label" == fork ]]; then
    python tools/ody/checks/model_e2e.py || return "$?"
  fi
  check_pin "$root" "$expected"
)

check_only=false
if [[ ${1-} == --check ]]; then
  check_only=true
  shift
fi
if [[ $# -ne 3 ]]; then
  error 'Usage: build_baselines.sh [--check] FORK_CHECKOUT STOCK_CHECKOUT NEW_LOG_DIR'
  exit 2
fi
fork=$(checkout_root "$1")
stock=$(checkout_root "$2")
log_dir=$(realpath -m -- "$3")
jobs=${RP74_BUILD_JOBS:-$(nproc)}
if [[ ! "$jobs" =~ ^[1-9][0-9]*$ || "$fork/" == "$stock/"* || "$stock/" == "$fork/"* ||
      "$log_dir/" == "$fork/"* || "$log_dir/" == "$stock/"* ]]; then
  error 'Use two independent checkout roots, a log directory outside both, and a positive job count.'
  exit 2
fi
if [[ -d "$fork/.venv" && -d "$stock/.venv" && "$fork/.venv" -ef "$stock/.venv" ]]; then
  error 'Use separate virtual environments for the two revisions.'
  exit 2
fi

mkdir -- "$log_dir"
preflight_failed=0
preflight "$fork" "$FORK_COMMIT" 2>&1 | tee "$log_dir/fork-preflight.log" || preflight_failed=1
preflight "$stock" "$STOCK_COMMIT" 2>&1 | tee "$log_dir/stock-preflight.log" || preflight_failed=1
if (( preflight_failed )) || "$check_only"; then
  exit "$preflight_failed"
fi

result=0
build fork "$fork" "$FORK_COMMIT" 2>&1 | tee "$log_dir/fork-build.log" || result=1
build stock "$stock" "$STOCK_COMMIT" 2>&1 | tee "$log_dir/stock-build.log" || result=1
exit "$result"
