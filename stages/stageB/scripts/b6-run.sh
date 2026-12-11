#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# b6-run.sh - one run of the stage B6 matrix (HDMA, differential H12): the same payload
# (drivers/test/b6/h12/run.sh), the same scenario list and the same device properties on
# configuration a, b or c. run-all.sh steps b6-a / b6-b / b6-c call it; docs/b6-integration.md.
#
#   scripts/b6-run.sh CFG NAME [REP]
#
# CFG   a   stock GKI + the stock modules of the P3 reference (out/p3/a/payload/modules-a.list)
#           + the stock copro_hdma.ko + our client of its exported API
#           (out/b6/hdma-test/psl_copro_hdma_test/psl_copro_hdma_test.ko)
#       b   mainline 6.12.58-stageb + out/drivers/mainline/base/modules-hdma.list (clean-room
#           stack + unmodified mainline dw-edma + glue psl_vivian_hdma + client psl_hdma_test)
#       c   stock GKI + out/drivers/stock/modules-hdma.list (the same drivers, ACK route)
#       bd  as b on the debug kernel (KASAN, lockdep, DMA-API debug, kmemleak ...)
# NAME  xfer      H2 - H7, sizes, channels: user-visible results must be identical on a, b, c
#       align     small and not page-aligned AP buffers
#       errors    H8 (injected abort), unreachable Vivian address, H9 (lost completion)
#       conc      H6 / H7 with the completions delayed by the device (hdma-delay-us=B6_DELAY_US)
#       stock-pm  a only: H10 (stall gate), H11 (suspend / resume, link cycle)
# REP   1 (default) -> out/b6/final/<CFG>/<NAME>/, 2 -> .../rerun/ (determinism)
#
# Environment: QEMU_VOLUME (psl-stageb-qemu), B6_TIMEOUT (QEMU wall-clock limit, default 1500; bd
#   3000), B6_DELAY_US (conc: 2000), experiments: B6_OUT (result root instead of out/b6/final,
#   below out/), B6_LOGP (log prefix instead of b6-final), B6_SETTLE_MS (1000)
# Output: run directory in the difftest/compare.sh layout: serial.log, <NAME>.transcript,
#   stdout.txt (the stable result lines: the user-visible output that is compared), info.txt,
#   hdma-events.txt (hdma lines of the transcript), modules.list, inputs.txt, kernel.txt,
#   summary.txt; bring-up log logs/b6-final-<CFG>-<NAME>[-rep2].log. The work directory (initramfs
#   with stock modules) is deleted after the run.
# Exit: 0 = psl-init done, no panic, payload_rc=0 and a results section; 1 otherwise; 2 usage.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../env.sh
source "$HERE/../env.sh"
S=$STAGEB_DIR
[ $# -ge 2 ] || { sed -n '3,/^set -euo/{/^set -euo/!p;}' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
CFG=$1 NAME=$2 REP=${3:-1}
VOL=${QEMU_VOLUME:-psl-stageb-qemu}
ROOT=${B6_OUT:-$OUT_DIR/b6/final}
case "$ROOT/" in "$OUT_DIR"/*) ;; *) die "B6_OUT must be an absolute path below $OUT_DIR" ;; esac
case "$CFG" in a|b|c|bd) ;; *) die "CFG must be a, b, c or bd" ;; esac
case "$REP" in 1|2) ;; *) die "REP must be 1 or 2" ;; esac
case "$NAME" in xfer|errors|conc|align) ;; stock-pm) [ "$CFG" = a ] || die "stock-pm exists on configuration a only" ;;
  *) die "unknown B6 run name $NAME (xfer align conc errors stock-pm)" ;; esac
TMO=${B6_TIMEOUT:-1500}; [ "$CFG" != bd ] || TMO=${B6_TIMEOUT:-3000}
PROPS=""
[ "$NAME" != conc ] || PROPS="hdma-delay-us=${B6_DELAY_US:-2000}"
LOGP=${B6_LOGP:-b6-final}-$CFG
RD=$ROOT/$CFG/$NAME
LOGN=$LOGP-$NAME
[ "$REP" = 1 ] || { RD=$RD/rerun; LOGN=$LOGN-rep2; }
WORK=$ROOT/$CFG/.work/$NAME-r$REP
SIMCTL=$OUT_DIR/p3/a/payload/cli-ref/bin/p3-simctl
[ -x "$SIMCTL" ] || die "$SIMCTL missing (frozen P3 payload)"

rm -rf "$WORK"; mkdir -p "$WORK/payload/bin" "$RD"
find "$RD" -mindepth 1 -maxdepth 1 ! -name rerun -exec rm -rf {} +
cp "$S/drivers/test/b6/h12/run.sh" "$WORK/payload/run.sh"
cp "$SIMCTL" "$WORK/payload/bin/"
printf 'NAME=%s\nSETTLE_MS=%s\n' "$NAME" "${B6_SETTLE_MS:-1000}" > "$WORK/payload/params"

runner=() kernel=""
case "$CFG" in
  a)
    P=$OUT_DIR/p3/a/payload
    KO=$OUT_DIR/b6/hdma-test/psl_copro_hdma_test/psl_copro_hdma_test.ko
    [ -f "$P/modules-a.list" ] || die "$P/modules-a.list missing (frozen P3 payload)"
    [ -f "$KO" ] || die "$KO missing (stock/hdma-test/build.sh)"
    {
      echo "# $LOGP-$NAME: out/p3/a/payload/modules-a.list + stock copro_hdma + psl_copro_hdma_test"
      grep -Ev '^[[:space:]]*(#|$)' "$P/modules-a.list"
      echo /fwfs/vendor_dlkm/lib/modules/copro_hdma.ko
      echo "/stageb/${KO#"$S"/}"
    } > "$RD/modules.list"
    runner=(run-stock.sh); kernel=$PSL_BOOT_DIR/boot/kernel ;;
  b|bd)
    v=base; [ "$CFG" = b ] || v=debug
    ml=$OUT_DIR/drivers/mainline/$v/modules-hdma.list
    [ -f "$ml" ] || die "$ml missing (HDMA=1 drivers/build.sh mainline)"
    { echo "# $LOGP-$NAME: ${ml#"$S"/}"; grep -Ev '^[[:space:]]*(#|$)' "$ml"; } > "$RD/modules.list"
    runner=(run-mainline.sh --variant "$v" --append cma=64M); kernel=$OUT_DIR/kernel/$v/Image ;;
  c)
    ml=$OUT_DIR/drivers/stock/modules-hdma.list
    [ -f "$ml" ] || die "$ml missing (HDMA=1 drivers/build.sh stock)"
    { echo "# $LOGP-$NAME: ${ml#"$S"/}"; grep -Ev '^[[:space:]]*(#|$)' "$ml"; } > "$RD/modules.list"
    runner=(run-stock.sh); kernel=$PSL_BOOT_DIR/boot/kernel ;;
esac
{
  echo "# inputs of $LOGN"
  echo "cfg=$CFG name=$NAME rep=$REP qemu_volume=$VOL device_props=${PROPS:-none}"
  echo "kernel sha256 $(shasum -a 256 "$kernel" | cut -c1-64)"
  echo "## modules (sha256 of the ones built here)"
  grep -v '^#' "$RD/modules.list" | while read -r ko rest; do
    case "$ko" in /stageb/*) echo "$(shasum -a 256 "$S/${ko#/stageb/}" | cut -c1-64) $ko $rest" ;; *) echo "(stock, by path) $ko $rest" ;; esac
  done
  echo "## payload files (sha256)"
  (cd "$WORK/payload" && find . -type f | LC_ALL=C sort | xargs shasum -a 256)
} > "$RD/inputs.txt"

args=("${runner[@]:1}" --icount --log "$LOGN" --workdir "$WORK" --modules "$RD/modules.list"
      --payload "$WORK/payload" --transcript "$RD/$NAME.transcript" --qemu-volume "$VOL" --timeout "$TMO")
[ -z "$PROPS" ] || args+=(--device-props "$PROPS")
printf '%q ' bash "stock/bringup/${runner[0]}" "${args[@]}" | sed "s#$S/##g" > "$RD/run.args"; echo >> "$RD/run.args"
log "b6-run: $LOGN -> ${RD#"$S"/}"
set +e
(cd "$S" && bash "stock/bringup/${runner[0]}" "${args[@]}") > "$RD/runner.txt" 2>&1
rc=$?
set -e
echo "runner exit status: $rc" >> "$RD/run.args"
LOGF=$LOG_DIR/$LOGN.log
cp "$LOGF" "$RD/serial.log"
sed -n '/^b6-h12: BEGIN results$/,/^b6-h12: END results$/p' "$LOGF" | sed '1d;$d' > "$RD/stdout.txt"
sed -n '/^b6-h12: BEGIN info$/,/^b6-h12: END info$/p' "$LOGF" | sed '1d;$d' > "$RD/info.txt"
[ ! -f "$RD/$NAME.transcript" ] || grep -a -E '^[0-9]+ [A-Z] (hdma|hook) ' "$RD/$NAME.transcript" > "$RD/hdma-events.txt" || true
sed -n 's/^# qemu: //p' "$RD/serial.log" > "$RD/qemu.txt"
{
  echo "# kernel problem scan of $LOGN"
  grep -anE 'BUG:|WARNING:|KASAN|UBSAN|kmemleak: [1-9]|possible circular|inconsistent lock|DMA-API: [a-z]|Oops|Call trace|Kernel panic|refcount_t|list_(add|del) corruption|unreferenced object|Unknown symbol|disagrees about version|Protected symbol' "$LOGF" |
    grep -avE 'DMA-API: (preallocated [0-9]+ debug entries|debugging enabled)' || true
} > "$RD/kernel.txt"
ok=1
[ "$rc" = 0 ] && grep -aq '^psl-init: done.*payload_rc=0' "$LOGF" && [ -s "$RD/stdout.txt" ] || ok=0
{
  echo "configuration $CFG run $NAME rep $REP: runner exit $rc, $(grep -a '^\[bringup\] verdict' "$LOGF" | tail -1 || echo 'no verdict')"
  grep -a -E '^b6-h12: (FAIL|[a-z-]+: [0-9]+ result|done)' "$LOGF" || true
  echo "results: $(grep -c '^hdma-test: RESULT' "$RD/stdout.txt" || true) RESULT lines, $(grep -c ' status=ok ' "$RD/stdout.txt" || true) status=ok, $(grep -c '^b6-h12: CHECK' "$RD/stdout.txt" || true) checks, $(grep -cE 'MISMATCH|RUN-ERROR' "$RD/stdout.txt" || true) bad checks"
  [ ! -f "$RD/hdma-events.txt" ] || echo "transcript: $(grep -c ' S hdma start ' "$RD/hdma-events.txt" || true) doorbells, $(grep -c ' D hdma done ' "$RD/hdma-events.txt" || true) done, $(grep -c ' X hdma ' "$RD/hdma-events.txt" || true) X hdma lines"
  echo "initramfs: $(sed -n 's/^# initramfs: .*(\([0-9]* bytes, sha256 [0-9a-f]*\),.*/\1/p' "$LOGF" | head -1)"
  echo "kernel problem lines: $(($(wc -l < "$RD/kernel.txt") - 1))"
  echo "verdict: $([ $ok = 1 ] && echo PASS || echo FAIL)"
} > "$RD/summary.txt"
# the work directory holds an initramfs with stock modules: never keep it
rm -rf "$WORK"
rmdir "$ROOT/$CFG/.work" 2>/dev/null || true
cat "$RD/summary.txt" >&2
[ $ok = 1 ]
