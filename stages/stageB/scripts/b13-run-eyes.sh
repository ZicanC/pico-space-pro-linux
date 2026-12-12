#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# b13-run-eyes.sh - prove, with a guest that draws, that the B13 eye backend turns every
# input frame into two panel frames - and that the test notices when it does not.
# Owner: B13 (docs/b13-eye-backend.md section 6).
#
#   scripts/b13-run-eyes.sh [--variant emu|emu-hmd] [--frames N] [--split lr|same|tb]
#                           [--only chain,nobackend,stale]
#
# Three cases, all three judged by the SAME scripts/b13-judge.py:
#   chain       frame-eyes=on                     must PASS
#   nobackend   the backend stays disconnected    must be DETECTED (judge fails)
#   stale       the backend freezes on one frame  must be DETECTED (judge fails)
# A reverse case counts as passed only when the judge actually fails on it: that is what
# makes the straight case worth anything. The pre-B13 screenshot tests are unaffected by
# all three (they look at the AP side only) - scripts/b11-run-frame.sh and the qtests
# are the regression check for that.
#
# Each case is one guest boot via scripts/b11-run-frame.sh (same kernel, same payload,
# same marker bands), so this script only adds the device properties and the judging.
# Results: out/b13/<case>/ (a copy of that case's frame-dir) and logs/b13-eyes-<case>.log.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/.." && pwd)"
VARIANT=emu
FRAMES=3
SPLIT=lr
ONLY=chain,nobackend,stale
while [ $# -gt 0 ]; do
  case "$1" in
    --variant) VARIANT=$2; shift 2 ;;
    --frames) FRAMES=$2; shift 2 ;;
    --split) SPLIT=$2; shift 2 ;;
    --only) ONLY=$2; shift 2 ;;
    -h|--help) sed -n '3,21p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "b13-run-eyes.sh: unknown option $1 (--help)" >&2; exit 2 ;;
  esac
done
case "$SPLIT" in lr|same|tb) ;; *) echo "--split must be lr, same or tb" >&2; exit 2 ;; esac

B13=$S/out/b13
mkdir -p "$B13"
# The container sees the repo copy as /stageb (stock/bringup/lib.sh br_c does the same map).
c() { printf '/stageb%s' "${1#"$S"}"; }

SCEN=$B13/stale.scenario
cat > "$SCEN" <<'EOF'
# b13-run-eyes.sh, case "stale": freeze the panels on the frame they are showing.
# <virtual ms> <hook command>; 1 ms is before the guest has drawn anything, so the first
# frame passes through (X frame skip why=stale-none) and every later one repeats it.
1 eyes fault stale 1000000
EOF

props_for() {
  case "$1" in
    chain)     printf 'frame-eyes=on,frame-eye-split=%s,frame-eye-tag=corner' "$SPLIT" ;;
    nobackend) printf '' ;;
    stale)     printf 'frame-eyes=on,frame-eye-split=%s,scenario=%s' "$SPLIT" "$(c "$SCEN")" ;;
  esac
}
# chain must pass, the reverse cases must be caught
wants_pass() { [ "$1" = chain ]; }

rc=0
summary=()
for case in ${ONLY//,/ }; do
  case "$case" in chain|nobackend|stale) ;; *) echo "unknown case $case" >&2; exit 2 ;; esac
  echo
  echo "=== case $case ($(props_for "$case" | sed 's/^$/no eye properties/'))"
  args=(--variant "$VARIANT" --frames "$FRAMES" --log "b13-eyes-$case")
  p=$(props_for "$case")
  [ -z "$p" ] || args+=(--device-props "$p")
  if ! bash "$S/scripts/b11-run-frame.sh" "${args[@]}"; then
    echo "[b13] FAIL case $case: the guest run itself failed"
    summary+=("$case:RUN-FAILED")
    rc=1
    continue
  fi
  d=$B13/$case
  rm -rf "$d"
  cp -a "$S/out/b11/run-$VARIANT/frames" "$d"

  jargs=("$d" "$S/userspace/tools" --split "$SPLIT" --min "$FRAMES")
  [ "$case" != chain ] || jargs+=(--pixels --tag)
  if python3 "$S/scripts/b13-judge.py" "${jargs[@]}"; then
    judged=PASS
  else
    judged=FAIL
  fi
  if wants_pass "$case"; then
    if [ "$judged" = PASS ]; then
      summary+=("$case:PASS")
    else
      echo "[b13] FAIL case $case was supposed to pass"
      summary+=("$case:UNEXPECTED-FAIL"); rc=1
    fi
  else
    if [ "$judged" = FAIL ]; then
      echo "[b13] case $case: detected, as required"
      summary+=("$case:DETECTED")
    else
      echo "[b13] FAIL case $case went UNDETECTED - the judge is not actually checking"
      summary+=("$case:MISSED"); rc=1
    fi
  fi
done

echo
echo "[b13] cases: ${summary[*]}"
echo "[b13] eyes verdict=$([ $rc = 0 ] && echo PASS || echo FAIL)"
exit "$rc"
