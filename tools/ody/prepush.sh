#!/usr/bin/env bash
# Pre-push checklist for RehkopfPilot releases. Run from a PC build of this fork (WSL / Ubuntu 24.04).
# usage: tools/ody/prepush.sh [--full] [--target ody-next|ody-test] [--rlogs DIR]
#   default (~4 min): build, models on PC, code scans, unit/UI tests, Honda car + safety tests,
#                     replay of a recorded Odyssey segment, submodule pins, pins pushed, release bump
#   --full          : also opendbc's whole suite on the pinned opendbc commit (tools/ody/opendbc_test.sh) and the A/B replay
# Exits non-zero if any required check fails. Warnings never fail the run.
set -uo pipefail
cd "$(git rev-parse --show-toplevel)"
ROOT=$PWD
default_rlogs() {  # first <users dir>/*/Documents/openpilot/rlogs that exists (users dir defaults to /mnt/c/Users); prints nothing if none
  local d
  for d in "${1:-/mnt/c/Users}"/*/Documents/openpilot/rlogs; do
    [ -d "$d" ] && { echo "$d"; return; }
  done
}
release_line() {  # is $1 a published release line (a branch a push is judged against)?
  case "$1" in ody-dev|ody-qa|ody-test|ody-next) return 0 ;; *) return 1 ;; esac
}
FULL=0; TARGET=""; TARGET_EXPLICIT=0; RLOGS="${RLOGS:-$(default_rlogs)}"
while [ $# -gt 0 ]; do
  case "$1" in
    --full) FULL=1 ;;
    --target) TARGET="$2"; TARGET_EXPLICIT=1; shift ;;
    --rlogs) RLOGS="$2"; shift ;;
    *) echo "unknown option $1"; exit 2 ;;
  esac; shift
done
source .venv/bin/activate
export PYTHONPATH="$ROOT"
CHECKS="$ROOT/tools/ody/checks"
LOG=$(mktemp -d)
FAILS=(); WARNS=()
step() {  # name, command...   (required)
  local name=$1; shift
  local t0=$SECONDS
  if "$@" > "$LOG/$name.log" 2>&1; then printf "  PASS  %-22s %4ss\n" "$name" $((SECONDS-t0))
  else printf "  FAIL  %-22s %4ss  (log: %s)\n" "$name" $((SECONDS-t0)) "$LOG/$name.log"; tail -15 "$LOG/$name.log" | sed 's/^/        | /'; FAILS+=("$name"); fi
}
warn() { printf "  WARN  %s\n" "$*"; WARNS+=("$*"); }
# which published ref the release audit and release bump compare with (--target, else upstream, else origin/ody-next)
AUDIT_REF=$(python -I "$CHECKS/audit_target.py" ${TARGET:+--target "$TARGET"} 2>"$LOG/audit_target.log"); AUDIT_RC=$?
while read -r w; do warn "$w"; done < <(grep "^WARN" "$LOG/audit_target.log" | sed 's/^WARN //')
# TARGET (used by pins_pushed) is the branch that was named (--target) or is the upstream, not the ody-next fallback
[ -z "$TARGET" ] && [ $AUDIT_RC = 0 ] && [ -n "$AUDIT_REF" ] && ! grep -q "^WARN" "$LOG/audit_target.log" && TARGET="${AUDIT_REF#origin/}"

echo "RehkopfPilot pre-push: $(git log --oneline -1) -> ${AUDIT_REF:-<no audit ref>}"
echo "build: $(cat BUILD_NAME 2>/dev/null) $(grep -o '"[^"]*"' openpilot/sunnypilot/common/version.h)"

# 1. build (params keys are compiled in, so a stale build gives false UnknownKeyName failures)
step build scons -j"$(nproc)"

# 2. the processes no unit test starts: driving model + driver monitoring, loaded and run on PC
step models python "$CHECKS/model_e2e.py"

# 3. static scans: unresolved imports, unregistered params keys, unknown services
step imports python -I "$CHECKS/importscan.py" "$ROOT"
step params python -I "$CHECKS/paramscan.py" "$ROOT"
step services python "$CHECKS/svcscan.py" "$ROOT"
step lint ruff check openpilot/selfdrive openpilot/sunnypilot openpilot/system openpilot/common tools/ody

# 4. tests: openpilot + sunnypilot unit/UI tests, Honda car and safety tests
#    locationd/calibrationd scenario tests assert comma's thresholds; MVL widened them on purpose (mount tolerance)
step pytest bash -c "cd openpilot && python -m pytest -q -p no:cacheprovider -n $(nproc) --timeout=300 common selfdrive system sunnypilot \
  --ignore=selfdrive/test/process_replay --ignore=selfdrive/ui/tests/diff \
  --deselect openpilot/selfdrive/locationd/test/test_calibrationd.py::TestCalibrationd::test_calibration_auto_reset \
  --deselect openpilot/selfdrive/locationd/test/test_locationd_scenarios.py::TestLocationdScenarios::test_consistent_gyro_spikes \
  --deselect openpilot/selfdrive/locationd/test/test_locationd_scenarios.py::TestLocationdScenarios::test_consistent_timing_spikes \
  --deselect openpilot/sunnypilot/selfdrive/locationd/tests/test_locationd.py::TestLocationdProc::test_params_gps \
  -k 'not onroad and not power_draw and not test_models_segs'"
#    timing-sensitive (waits 5 s for a param); alone and retried so CPU load from the parallel run can't fail it.
#    It passes 10/10 on a quiet machine but failed 3 back-to-back retries right after the parallel run, so wait
#    (up to 60 s) for the 1-minute load average to drop under a quarter of the cores, and pause between retries.
settle() { for _ in $(seq 30); do awk -v n="$(nproc)" '{exit !($1 < n / 4)}' /proc/loadavg && return; sleep 2; done; }
settle
step locationd_gps bash -c "cd openpilot && for i in 1 2 3; do timeout 120 python -m pytest -q -p no:cacheprovider --timeout=60 \
  sunnypilot/selfdrive/locationd/tests/test_locationd.py::TestLocationdProc::test_params_gps && exit 0; sleep 10; done; exit 1"
#    settings pages are built only at UI start and drawn only when opened: build + render every one offscreen;
#    also fails on card labels that don't fit (run into the icon or wrap past the card)
step settings_ui python tools/ody/checks/settings_render.py "$LOG/settings"
#    onroad status pills: every pill layout fits beside the navigation panel and the side panel (real font, offscreen)
step pills_ui python tools/ody/checks/status_pills_fit.py
step label_fit python -I "$CHECKS/test_label_fit.py"
step honda_car env PYTHONPATH="$ROOT/opendbc_repo:$ROOT" python -m pytest -q -p no:cacheprovider opendbc_repo/opendbc/car/honda/tests
#    same tests split across workers: the Odyssey get_params sets class-level CarControllerParams values, so a test
#    can pass serially only because an earlier test built Odyssey params in the same process
step honda_car_parallel env PYTHONPATH="$ROOT/opendbc_repo:$ROOT" python -m pytest -q -p no:cacheprovider -n "$(nproc)" \
  opendbc_repo/opendbc/car/honda/tests
step honda_safety env PYTHONPATH="$ROOT/opendbc_repo:$ROOT" python -m pytest -q -p no:cacheprovider opendbc_repo/opendbc/safety/tests/test_honda.py
#    tests for the tools in tools/ody
step ody_tests python -m pytest -q -p no:cacheprovider tools/ody/tests

# 5. card + controlsd + plannerd + selfdrived from this build on a recorded Odyssey drive (newest pulled segment with openpilot long)
#    A real push (--target given, or the upstream is a release line) fails the run on a missing segment; any other run only warns.
SEG=$(python tools/ody/replay_segments.py --pick-newest-long "$RLOGS" 2>/dev/null | tail -1)
if [ -n "$SEG" ]; then step replay python tools/ody/replay_segments.py "$SEG"
elif [ -n "$TARGET" ] && { [ "$TARGET_EXPLICIT" = 1 ] || release_line "$TARGET"; }; then
  printf "  FAIL  %-22s no segment with openpilot long under '%s' (pass --rlogs DIR), so the own-drive replay did not run for a push to %s\n" replay "$RLOGS" "$TARGET"
  FAILS+=("replay")
else warn "no segment with openpilot long under '$RLOGS', skipped own-drive replay"; fi

# 6. submodule pins: does our tinygrad contain the pin comma's current master expects? (informational)
python "$CHECKS/pin_check.py" > "$LOG/pins.log" 2>&1; sed 's/^/        /' "$LOG/pins.log"
grep -q "^WARN" "$LOG/pins.log" && warn "submodule pins: see above"

# 6b. every submodule pin must be on its .gitmodules remote (a device update fetches from there)
step pins_pushed python -I "$CHECKS/pins_pushed.py" "$ROOT" --target "$TARGET"
while read -r w; do warn "$w"; done < <(grep "^WARN" "$LOG/pins_pushed.log" | sed 's/^WARN //')

# 7. release audit vs the published branch: params keys whose type changed (and their readers), commits with
#    no real author identity in openpilot or in the opendbc pin range, cereal fields whose ordinal changed name or type
if [ $AUDIT_RC != 0 ]; then
  printf "  FAIL  %-22s\n" release_audit
  sed 's/^/        | /' "$LOG/audit_target.log"
  FAILS+=("release_audit")
elif [ -n "$AUDIT_REF" ]; then
  step release_audit python -I "$CHECKS/release_audit.py" "$ROOT" "$AUDIT_REF"
  while read -r w; do warn "$w"; done < <(grep "^WARN" "$LOG/release_audit.log" | sed 's/^WARN //')
  step cereal_audit python -I "$CHECKS/cereal_audit.py" "$ROOT" "$AUDIT_REF"
  while read -r w; do warn "$w"; done < <(grep "^WARN" "$LOG/cereal_audit.log" | sed 's/^WARN //')
fi

# 8. release bump: a push to ody-next/ody-test should carry a new codename + release-date version
if [ -n "$AUDIT_REF" ]; then
  git diff --quiet "$AUDIT_REF" HEAD -- BUILD_NAME && warn "BUILD_NAME unchanged vs $AUDIT_REF (next codename? see NOTES)"
  git diff --quiet "$AUDIT_REF" HEAD -- openpilot/sunnypilot/common/version.h && warn "version.h unchanged vs $AUDIT_REF (should be today's date YYYY.MM.DD)"
  today=$(date +%Y.%m.%d); grep -q "\"$today" openpilot/sunnypilot/common/version.h || warn "version is not today's date ($today)"
fi

if [ $FULL = 1 ]; then
  # tests the pinned opendbc commit, fetched from the local submodule so unpushed commits work
  step opendbc_suite tools/ody/opendbc_test.sh "$(git rev-parse HEAD:opendbc_repo)" "$HOME/opendbc" "$ROOT/opendbc_repo"
  step replay_ab tools/ody/replay_ab.sh
fi

echo
if [ ${#FAILS[@]} -gt 0 ]; then echo "PRE-PUSH: FAILED (${FAILS[*]})"; exit 1; fi
echo "PRE-PUSH: OK (${#WARNS[@]} warnings) in ${SECONDS}s"
