#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# run-compare.sh - tests of difftest/compare.sh (docs/transcript-v2.md section 7).
#
#   qemu/test/tools-selftest/run-compare.sh [--log NAME]
#
# Synthetic run directories (compare-fixtures/: ref, same, changed, batch, kick0, msgkick) with
# expected verdicts (and, for the N12 batching rule O-2, expected output lines), then the real P1
# userspace / bring-up runs that exist (out/userspace/runs, logs/*.log) as smoke tests with
# expected exit codes. Log: logs/<NAME>.log (default p1-tools-compare). The --out case
# writes to $COMPARE_OUT (default out/p1-tools/compare-ref-ref).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../../env.sh
source "$HERE/../../../env.sh"
NAME=p1-tools-compare
[ "${1:-}" = --log ] && NAME=$2
LOG="$LOG_DIR/$NAME.log"
CMP="$STAGEB_DIR/difftest/compare.sh"
F="$HERE/compare-fixtures"
R="$OUT_DIR/userspace/runs"
fail=0
echo "# run-compare.sh $(date -u +%FT%TZ)  compare.sh sha256 $(shasum -a 256 "$CMP" | cut -c1-16)" > "$LOG"

GREP=()   # set for one call of t: regexes the compare.sh output must contain (grep -E)
t() {   # expected-exit description args...
  local want=$1 desc=$2; shift 2
  local p
  for p in "$@"; do
    case "$p" in /*) [ -e "$p" ] || [ "$want" = 2 ] || { echo "SKIP ($desc): missing $p" >> "$LOG"; log "SKIP $desc"; return 0; } ;; esac
  done
  echo >> "$LOG"
  echo "######## expect exit $want: $desc" >> "$LOG"
  echo "# compare.sh ${*//$STAGEB_DIR\//}" >> "$LOG"
  set +e
  bash "$CMP" "$@" > "$LOG.tmp" 2>&1
  local rc=$?
  set -e
  sed "s#$STAGEB_DIR/##g" "$LOG.tmp" >> "$LOG"
  local g miss=""
  for g in ${GREP[@]+"${GREP[@]}"}; do
    grep -Eq -- "$g" "$LOG.tmp" || miss="$miss /$g/"
  done
  rm -f "$LOG.tmp"
  GREP=()
  if [ "$rc" = "$want" ] && [ -z "$miss" ]; then echo "# PASS (exit $rc)" >> "$LOG"; log "PASS exit $rc: $desc"
  elif [ "$rc" = "$want" ]; then echo "# FAIL (exit $rc, missing output:$miss)" >> "$LOG"; log "FAIL exit $rc, missing output:$miss: $desc"; fail=1
  else echo "# FAIL (exit $rc, expected $want)" >> "$LOG"; log "FAIL exit $rc (want $want): $desc"; fail=1
  fi
}

# synthetic
t 0 "synthetic: ref vs same (stdout equal, strace equal after pid/fd/ptr/seqno normalisation, transcripts semantically equal)" \
  --pair a-b "$F/ref" "$F/same"
t 1 "synthetic: ref vs changed (stdout line, extra ioctl, rpmsg payload byte)" --pair a-c "$F/ref" "$F/changed"
CROUT=${COMPARE_OUT:-$OUT_DIR/p1-tools/compare-ref-ref}   # p3-ab: COMPARE_OUT=out/p3/ab/...
mkdir -p "$CROUT"
t 0 "synthetic: --strict is accepted, --out writes the report" --strict --out "$CROUT" "$F/ref" "$F/ref"
# N12 batching rule (O-2, docs/p3-fixes.md section 7): compare.sh uses tdiff --batch-tolerance
GREP=('^batching \(info\) +2 tolerated: ipc\.d2c0 kick-word w=\[0x1\] a 1 / b 2; vq0 kick q=0 a 1 / b 2$'
      'count vq0 kick q=0: a 1, b 2 - within the batching tolerance 1 \(info\)' '^transcript +IDENTICAL')
t 0 "synthetic: ref vs batch (one rx-refill vq0 kick + kick word 0x1 more: coalescing, O-2): PASS, delta listed as info" \
  --pair a-b "$F/ref" "$F/batch"
GREP=('^    --- count vq0 kick q=0: a 1, b 2$')
t 1 "synthetic: ref vs batch with --exact-counts (tdiff without --batch-tolerance): FAIL" --exact-counts --pair a-b "$F/ref" "$F/batch"
GREP=('--- count vq0 kick q=0: a 1, b 0 \[batching class, but 0 on one side: not tolerated\]')
t 1 "synthetic: ref vs kick0 (the only vq0 kick + kick word missing): never tolerated, FAIL" --pair a-b "$F/ref" "$F/kick0"
GREP=('^    --- count vq1 kick q=1: a 4, b 3$' '^    --- count ipc\.d2c0 kick-word w=\[0x2\]: a 4, b 3$')
t 1 "synthetic: ref vs msgkick (one vq1 kick + kick word 0x2 missing: per message, exact): FAIL" --pair a-b "$F/ref" "$F/msgkick"
t 2 "missing run directory" "$F/ref" "$F/does-not-exist"
t 2 "no transcript and no userspace output: INCOMPLETE" "$F" "$F"
# real P1 runs (userspace agent runs; device model under construction)
# transcript named by the '[bringup] transcript:' line of a P1 run's serial log (host path); the P1
# work dirs out/userspace/work/ are intermediates (scripts/clean.sh, userspace/build.sh remove
# them): a case whose transcript is gone is skipped (t checks absolute paths) instead of failing
trof() {
  local f
  f=$(sed -n 's/^\[bringup\] transcript: \(\/[^ ]*\) .*/\1/p' "$LOG_DIR/$(basename "$1").log" 2>/dev/null | tail -1)
  case "$f" in /stageb/*) echo "$STAGEB_DIR/${f#/stageb/}" ;; "") echo "$STAGEB_DIR/missing-transcript-of-$(basename "$1")" ;; *) echo "$f" ;; esac
}
t 0 "real: m0 scenario vs its rerun (mainline kernel, no modules)" \
  --transcript-a "$(trof "$R/p1-userspace-m0-scenario")" --transcript-b "$(trof "$R/p1-userspace-m0-scenario-b")" \
  "$R/p1-userspace-m0-scenario" "$R/p1-userspace-m0-scenario-b"
t 1 "real: stock-kernel scenario (a) vs mainline without modules (m0)" --pair a-m0 "$R/p1-userspace-a-scenario" "$R/p1-userspace-m0-scenario"
t 1 "real: ABI tests stock stack vs no modules" "$R/p1-userspace-a-abi" "$R/p1-userspace-m0-abi"
t 0 "real: bring-up serial logs (PAYLOAD section + transcript from the [bringup] line), P1-0 baseline vs rerun" \
  "$LOG_DIR/p1-infra-p10-baseline.log" "$LOG_DIR/p1-infra-p10-baseline-b.log"
[ ! -f "$CROUT/report.txt" ] || echo "# --out report: ${CROUT#"$STAGEB_DIR"/}/report.txt ($(wc -l < "$CROUT/report.txt" | tr -d ' ') lines)" >> "$LOG"
echo >> "$LOG"
echo "# verdict: $([ "$fail" = 0 ] && echo PASS || echo FAIL)" >> "$LOG"
tail -1 "$LOG" >&2
exit "$fail"
