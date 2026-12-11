#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# run-real.sh - tnorm/tdiff on the real transcripts that exist under logs/ and out/
# (task P1-10 item 5; docs/transcript-v2.md section 8).
#
#   qemu/test/tools-selftest/run-real.sh [--log NAME]
#
# Pairs (skipped with a note when a file is missing; inputs are recorded with their sha256):
#   P1-0 (v1, skeleton model): critic-emu p10-icount-a vs -b (must be identical, raw and semantic),
#        vs p10-noicount, vs p10-topo2-icount (topology 0 vs 2)
#   P1 bring-up (v2): same-command reruns (-b), icount vs non-icount, qtest-skel reruns
# Log: logs/<NAME>.log (default p1-tools-real). Exit 0 when every "must be identical" pair is.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../../env.sh
source "$HERE/../../../env.sh"
NAME=p1-tools-real
[ "${1:-}" = --log ] && NAME=$2
LOG="$LOG_DIR/$NAME.log"
T="$HERE/.."
S="$STAGEB_DIR"
fail=0
echo "# run-real.sh $(date -u +%FT%TZ)  tnorm $(shasum -a 256 "$T/tnorm.py" | cut -c1-16) tdiff $(shasum -a 256 "$T/tdiff.py" | cut -c1-16)" > "$LOG"

pair() {   # must(identical|report) mode A B [extra tdiff args]
  local must=$1 mode=$2 a=$3 b=$4; shift 4
  echo >> "$LOG"
  echo "######## [$must] tdiff $mode $* ${a#$S/} ${b#$S/}" >> "$LOG"
  for f in "$a" "$b"; do
    if [ ! -f "$f" ]; then echo "SKIP: missing $f" >> "$LOG"; return 0; fi
    echo "# input ${f#$S/} sha256 $(shasum -a 256 "$f" | cut -c1-16) lines $(wc -l < "$f" | tr -d ' ')" >> "$LOG"
  done
  set +e
  python3 -I "$T/tdiff.py" "$mode" --max-lines 40 "$@" "$a" "$b" >> "$LOG" 2>&1
  local rc=$?
  set -e
  echo "# exit $rc" >> "$LOG"
  if [ "$must" = identical ] && [ "$rc" != 0 ]; then
    fail=1
    echo "# FAIL: expected identical" >> "$LOG"
  fi
  log "[$must] $mode ${a##*/} vs ${b##*/}: exit $rc"
}

C="$S/out/critic-emu"
L="$S/logs"
# ---- P1-0, transcript v1, skeleton endpoint (P0 critic runs) ----
pair identical --raw      "$C/p10-icount-a.transcript" "$C/p10-icount-b.transcript"
pair identical --raw      "$C/p10-icount-a.transcript" "$C/p10-icount-b.transcript" --keep-cfg
pair identical --semantic "$C/p10-icount-a.transcript" "$C/p10-icount-b.transcript"
pair report    --raw      "$C/p10-icount-a.transcript" "$C/p10-noicount.transcript" --keep-cfg
pair report    --semantic "$C/p10-icount-a.transcript" "$C/p10-noicount.transcript"
pair report    --raw      "$C/p10-icount-a.transcript" "$C/p10-topo2-icount.transcript"
pair report    --semantic "$C/p10-icount-a.transcript" "$C/p10-topo2-icount.transcript"
# ---- P1 bring-up, transcript v2 (device model under construction) ----
pair identical --raw      "$L/p1-infra-p10-baseline.transcript" "$L/p1-infra-p10-baseline-b.transcript"
pair identical --semantic "$L/p1-infra-p10-baseline.transcript" "$L/p1-infra-p10-baseline-b.transcript"
pair identical --raw      "$L/p1-dm-core-stock-handshake.transcript" "$L/p1-dm-core-stock-handshake-b.transcript"
pair identical --semantic "$L/p1-dm-core-stock-handshake.transcript" "$L/p1-dm-core-stock-handshake-b.transcript"
pair report    --semantic "$L/p1-dm-core-stock-handshake.transcript" "$L/p1-dm-core-stock-noicount.transcript"
pair identical --raw      "$L/p1-dm-virtio-stock-int-ns.transcript" "$L/p1-dm-virtio-stock-int-ns-b.transcript"
pair identical --semantic "$L/p1-dm-virtio-stock-int-ns.transcript" "$L/p1-dm-virtio-stock-int-ns-b.transcript"
pair report    --semantic "$L/p1-dm-virtio-stock-int.transcript" "$L/p1-dm-virtio-stock-int-sync.transcript"
pair report    --raw      "$S/out/p1-interfaces/qtest-skel-1.transcript" "$S/out/p1-interfaces/qtest-skel-2.transcript"
pair identical --raw      "$S/out/p1-interfaces/qtest-skel-mock-1.transcript" "$S/out/p1-interfaces/qtest-skel-mock-2.transcript"
pair identical --semantic "$S/out/p1-interfaces/qtest-skel-mock-1.transcript" "$S/out/p1-interfaces/qtest-skel-mock-2.transcript"
echo >> "$LOG"
echo "# verdict: $([ "$fail" = 0 ] && echo PASS || echo FAIL) (all 'identical' pairs identical)" >> "$LOG"
tail -1 "$LOG" >&2
exit "$fail"
