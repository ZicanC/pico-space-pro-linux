#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# run-hdma.sh - B6: mainline dw-edma (psl_dw_edma) + psl_vivian_hdma + psl_hdma_test on the
# clean-room stack, one boot per configuration, and the comparison of the stable output.
#
#   drivers/test/b6/run-hdma.sh b|c|bd|b1 ...   run the named configurations
#   drivers/test/b6/run-hdma.sh compare         compare the results that exist
#   drivers/test/b6/run-hdma.sh all             b c compare
#
#   b   mainline 6.12.58-stageb + out/drivers/mainline/base/modules-hdma.list
#   c   stock GKI + out/drivers/stock/modules-hdma.list
#   bd  as b on the debug kernel (KASAN, lockdep, DMA-API debug, kmemleak)
#   b1  as b with psl_vivian_hdma nr_irqs=1 (one MSI vector shared by all channels)
#
# Environment: REP (1; N > 1 writes to out/b6/<cfg>-rep<N>), LIFECYCLE (1), TIMEOUT (900;
#              bd 2400), QEMU_VOLUME (psl-stageb-qemu), DEVPROPS (extra vivian-ep properties)
# Output: out/b6/<cfg>[-repN]/ serial.log hdma.transcript hdma-events.txt common.txt own.txt
#         info.txt kernel.txt summary.txt runner.txt; out/b6/drv-compare.txt;
#         logs/b6-drv-run-<cfg>[-repN].log (the bring-up log), logs/b6-drv-compare.log
# Needs: HDMA=1 drivers/build.sh mainline|stock psl_dw_edma (DEBUG=1 for bd) and
#        out/p3/a/payload/cli-ref/bin/p3-simctl (read only; model hooks through sim_ctl).
# Without the model's HDMA engine only the probe state is checked (no transfers).
# Exit: 0 = every run passed (and compare found no difference), 1 otherwise.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=../../../env.sh
source "$S/env.sh"

# The rest is one function, parsed completely before it runs (as in
# drivers/test/p3/run-b.sh): editing this file while a long run is in flight
# must not change the running instance.
main() {

REP=${REP:-1} LIFECYCLE=${LIFECYCLE:-1} QVOL=${QEMU_VOLUME:-psl-stageb-qemu}
B6=$OUT_DIR/b6
SIMCTL=$OUT_DIR/p3/a/payload/cli-ref/bin/p3-simctl

run_cfg() {  # b|c|bd|b1
  local cfg=$1 tmo=${TIMEOUT:-900} name=$1 rc=0 ml
  [ "$REP" = 1 ] || name=$cfg-rep$REP
  local d=$B6/$name w=$B6/$name/work logn=b6-drv-run-$name
  local runner=()
  case "$cfg" in
    b|b1) ml=$OUT_DIR/drivers/mainline/base/modules-hdma.list
          runner=(run-mainline.sh --variant base) ;;
    bd)   ml=$OUT_DIR/drivers/mainline/debug/modules-hdma.list; tmo=${TIMEOUT:-2400}
          runner=(run-mainline.sh --variant debug) ;;
    c)    ml=$OUT_DIR/drivers/stock/modules-hdma.list
          runner=(run-stock.sh) ;;
    *)    die "unknown configuration $cfg" ;;
  esac
  [ -f "$ml" ] || die "$ml missing (HDMA=1 drivers/build.sh ...)"
  [ -x "$SIMCTL" ] || die "$SIMCTL missing"
  mkdir -p "$w/payload/bin"
  find "$d" -mindepth 1 -maxdepth 1 -type f -delete      # results of an earlier run
  if [ "$cfg" = b1 ]; then
    sed 's#/psl_vivian_hdma\.ko$#& nr_irqs=1#' "$ml" > "$w/modules.in"; ml=$w/modules.in
  fi
  [ "$cfg" = c ] || runner+=(--append cma=64M)
  cp "$HERE/payload/run.sh" "$w/payload/run.sh"
  cp "$SIMCTL" "$w/payload/bin/"
  printf '%s\n' "LIFECYCLE=$LIFECYCLE" > "$w/payload/params"
  log "b6 hdma: configuration $name -> ${d#"$S"/}"
  set +e
  (cd "$S" && bash "stock/bringup/${runner[0]}" "${runner[@]:1}" --modules "$ml" \
     --icount --log "$logn" --workdir "$w" --payload "$w/payload" \
     --transcript "$d/hdma.transcript" --qemu-volume "$QVOL" --timeout "$tmo" \
     ${DEVPROPS:+--device-props "$DEVPROPS"} > "$d/runner.txt" 2>&1)
  rc=$?
  set -e
  local lf=$LOG_DIR/$logn.log ph
  cp "$lf" "$d/serial.log"
  for ph in common own info; do
    sed -n "/^b6-hdma: BEGIN $ph\$/,/^b6-hdma: END $ph\$/p" "$lf" | sed '1d;$d' > "$d/$ph.txt"
  done
  [ ! -f "$d/hdma.transcript" ] || grep -a ' hdma ' "$d/hdma.transcript" > "$d/hdma-events.txt" || true
  {
    echo "# kernel problem scan of $logn"
    grep -anE 'BUG:|WARNING:|KASAN|UBSAN|kmemleak: [1-9]|possible circular|inconsistent lock|DMA-API: [a-z]|Oops|Call trace|Kernel panic|refcount_t|list_(add|del) corruption|unreferenced object|Unknown symbol|disagrees about version|Protected symbol' "$lf" |
      grep -avE 'DMA-API: (preallocated [0-9]+ debug entries|debugging enabled)' || true
  } > "$d/kernel.txt"
  {
    echo "configuration $name: runner exit $rc, $(grep -a '^\[bringup\] verdict' "$lf" || echo 'no verdict')"
    grep -a -E '^b6-hdma: (engine|FAIL|common done|own done|done)' "$lf" || true
    for ph in common own; do
      echo "$ph: $(grep -c '^hdma-test: RESULT' "$d/$ph.txt" || true) results, $(grep -c 'status=ok' "$d/$ph.txt" || true) ok, $(grep -c 'status=aborted' "$d/$ph.txt" || true) aborted, $(grep -cE 'status=(timeout|error)|verify=fail|MISMATCH|RUN-ERROR' "$d/$ph.txt" || true) bad, $(grep -c '^b6-hdma: CHECK' "$d/$ph.txt" || true) checks"
    done
    [ ! -f "$d/hdma-events.txt" ] || echo "transcript: $(grep -c ' doorbell\| D hdma start\|S hdma start' "$d/hdma-events.txt" || true) start lines, $(grep -c '^X\| X hdma ' "$d/hdma-events.txt" || true) X lines"
    echo "kernel problem lines: $(($(wc -l < "$d/kernel.txt") - 1))"
  } > "$d/summary.txt"
  # the initramfs holds stock modules (c): never keep it
  find "$w" -depth -delete
  cat "$d/summary.txt" >&2
  [ "$rc" = 0 ] && [ -s "$d/common.txt" ] &&
    ! grep -qE 'status=(timeout|error)|verify=fail|MISMATCH|RUN-ERROR' "$d/common.txt" "$d/own.txt" &&
    ! grep -q '^b6-hdma: FAIL' "$lf" && [ "$(($(wc -l < "$d/kernel.txt")))" = 1 ]
}

compare() {
  local out=$B6/drv-compare.txt x y ph bad=0 pair
  {
    echo "# b6 hdma: stable output of psl_hdma_test, byte comparison ($(date -u +%FT%TZ))"
    for ph in common own; do
      for x in "$B6"/*/; do
        x=$(basename "$x")
        [ -s "$B6/$x/$ph.txt" ] && echo "$ph $x: sha256 $(shasum -a 256 "$B6/$x/$ph.txt" | cut -c1-64) $(grep -c '^hdma-test: RESULT' "$B6/$x/$ph.txt") results"
      done
    done
    for ph in common own; do
      for pair in "b c" "b b1" "b bd" "b b-rep2" "c c-rep2"; do
        x=${pair% *}; y=${pair#* }
        [ -s "$B6/$x/$ph.txt" ] && [ -s "$B6/$y/$ph.txt" ] || { [ "$pair" != "b c" ] || { echo "$ph $x vs $y: MISSING"; bad=1; }; continue; }
        if diff -u "$B6/$x/$ph.txt" "$B6/$y/$ph.txt" > "$B6/drv-diff.tmp"; then echo "$ph $x vs $y: IDENTICAL"
        else echo "$ph $x vs $y: DIFFERENT"; cat "$B6/drv-diff.tmp"; bad=1; fi
      done
    done
    for pair in "b b-rep2" "c c-rep2"; do
      x=${pair% *}; y=${pair#* }
      [ -s "$B6/$x/hdma-events.txt" ] && [ -s "$B6/$y/hdma-events.txt" ] || continue
      if cmp -s "$B6/$x/hdma.transcript" "$B6/$y/hdma.transcript"; then echo "transcript $x vs $y: IDENTICAL"
      else echo "transcript $x vs $y: DIFFERENT"; bad=1; fi
    done
    rm -f "$B6/drv-diff.tmp"
    echo "COMPARE: $([ "$bad" = 0 ] && echo PASS || echo FAIL)"
  } > "$out"
  cp "$out" "$LOG_DIR/b6-drv-compare.log"
  cat "$out" >&2
  return "$bad"
}

[ $# -ge 1 ] || { sed -n '3,/^set -euo/{/^set -euo/!p;}' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
mkdir -p "$B6"
fail=0
for w in "$@"; do
  case "$w" in
    all) for c in b c; do run_cfg "$c" || fail=1; done; compare || fail=1 ;;
    compare) compare || fail=1 ;;
    b|c|bd|b1) run_cfg "$w" || fail=1 ;;
    -h|--help) sed -n '3,/^set -euo/{/^set -euo/!p;}' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown argument $w" ;;
  esac
done
exit "$fail"
}

main "$@"
