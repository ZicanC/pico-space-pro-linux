#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# run-tsync.sh - B8 time sync: run userspace/tsync-tests/tsync-abi on the three configurations
# with the guest counter at 19.2 MHz and compare what user space sees.
#
#   drivers/test/b8/run-tsync.sh a|b|c|bd ...   run the named configurations (one boot each)
#   drivers/test/b8/run-tsync.sh compare        compare the results that exist
#   drivers/test/b8/run-tsync.sh all            a b c compare
#
#   a   stock GKI + stock copro stack + stock time_sync.ko as the 14th module
#       (stock/bringup/run-stock.sh with BR_STOCK_TSYNC=1)
#   b   mainline 6.12.58-stageb + out/drivers/mainline/base/modules.tsync.list
#   c   stock GKI + out/drivers/stock/modules.tsync.list (clean-room stack + psl_time_sync)
#   bd  as b on the debug kernel (KASAN, lockdep, ...): not part of the comparison (its own
#       pulse schedule, T0_DEBUG, because it boots later), only "all checks pass, no report"
#
# Pulses: until the model has a time sync peer, the Vivian side is a model scenario file that
# injects one message per pulse with the raw hook, at the absolute virtual time T_k:
#   <T_k ms> x-ipc-v2a 5 0x30530705 <k> <vts lo> <vts hi> <mcu lo> <mcu hi>
#   T_k = T0 + k * PERIOD, tick_k = floor(T_k / P), vts_k = qns(tick_k) + V0 + VSTEP * k,
#   mcu_k = MCU0 + k (docs/b8-timesync-spec.md 5.6: the reference vector uses these values).
# tsync-abi derives tick_k from the same schedule. With the peer: replace the scenario by
# "<t> tsync on" + "<t> tsync arm T0 PERIOD COUNT" (PEER=1 does that) and tsync-abi runs with
# --vclock peer; nothing else changes.
#
# Environment: T0 (30000) PERIOD (1000) COUNT (36) CNTFRQ (19200000) T0_DEBUG (90000)
#              PEER (0) QEMU_VOLUME (psl-stageb-qemu) TIMEOUT (900; bd 2400)
#              PEER=1: the model's time-sync peer sends the messages (tsync on / arm / set mcu-off
#              in the scenario, tsync-ipc-delay=0); TS_OUT, TS_LOGP: other result directory / log
#              prefix, e.g. PEER=1 TS_OUT=out/b8/tsync-peer TS_LOGP=b8-ts-peer (keeps the raw-hook
#              results in out/b8/tsync)
# Output: out/b8/tsync/<cfg>/ serial.log tsync.transcript common.tap [own.tap] kernel.txt
#         summary.txt, out/b8/tsync/scenario-<T0>.txt, out/b8/tsync/compare.txt;
#         logs/b8-ts-run-<cfg>.log (the bring-up log), logs/b8-ts-compare.log
# Needs: TSYNC=1 drivers/build.sh mainline|stock psl_time_sync, userspace/build.sh --tsync-tests
# Exit: 0 = every configuration run passed (and compare found no difference), 1 otherwise.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=../../../env.sh
source "$S/env.sh"

T0=${T0:-30000} PERIOD=${PERIOD:-1000} COUNT=${COUNT:-36} CNTFRQ=${CNTFRQ:-19200000}
T0_DEBUG=${T0_DEBUG:-90000} PEER=${PEER:-0} QVOL=${QEMU_VOLUME:-psl-stageb-qemu}
V0=5000000000 VSTEP=1000 MCU0=100000
K_OWN=24 K_AUX=26 K_PCI=33          # first pulse of the phases only psl_time_sync gets
B8=${TS_OUT:-$OUT_DIR/b8/tsync}          # TS_OUT: other result directory (below out/)
BIN=$OUT_DIR/b8/tsync/bin/tsync-abi
LOGP=${TS_LOGP:-b8-ts}                   # TS_LOGP: other log prefix (logs/<prefix>-run-<cfg>.log)
CNTP=$((1000000000 / CNTFRQ))
[ "$COUNT" -gt $((K_PCI + 1)) ] || die "COUNT must be at least $((K_PCI + 2))"

scenario() {  # t0 -> file
  local f=$B8/scenario-$1.txt
  if [ "$PEER" = 1 ]; then
    # peer: on, absolute schedule, coproMcuOffset stepped per pulse (MCU0 + k, set 400 ms before
    # pulse k) - the same per-pulse values the raw scenario injects
    {
      echo "1000 tsync on"; echo "1000 tsync arm $1 $PERIOD $COUNT"
      local k=0
      while [ "$k" -lt "$COUNT" ]; do echo "$(($1 + k * PERIOD - 400)) tsync set mcu-off $((MCU0 + k))"; k=$((k + 1)); done
    } | sort -n -s -k1,1 > "$f"
  else
    python3 -I "$HERE/gen-scenario.py" "$1" "$PERIOD" "$COUNT" "$CNTP" "$V0" "$VSTEP" "$MCU0" > "$f"
  fi
  echo "$f"
}

run_cfg() {  # a|b|c|bd
  local cfg=$1 t0=$T0 own=1 tmo=${TIMEOUT:-900} logn=$LOGP-run-$1 scen rc=0
  local d=$B8/$1 w=$B8/$1/work
  local runner=() env=()
  case "$cfg" in
    a)  own=0; env=(BR_STOCK_TSYNC=1); runner=(run-stock.sh) ;;
    b)  runner=(run-mainline.sh --variant base --modules "$OUT_DIR/drivers/mainline/base/modules.tsync.list" --append cma=64M) ;;
    bd) t0=$T0_DEBUG; tmo=${TIMEOUT:-2400}
        runner=(run-mainline.sh --variant debug --modules "$OUT_DIR/drivers/mainline/debug/modules.tsync.list" --append cma=64M) ;;
    c)  runner=(run-stock.sh --modules "$OUT_DIR/drivers/stock/modules.tsync.list") ;;
    *)  die "unknown configuration $cfg" ;;
  esac
  [ -x "$BIN" ] || die "$BIN missing (userspace/build.sh --tsync-tests)"
  mkdir -p "$w/payload/bin"
  find "$d" -mindepth 1 -maxdepth 1 -type f -delete      # results of an earlier run
  scen=$(scenario "$t0")
  cp "$HERE/payload/run.sh" "$w/payload/run.sh"
  cp "$BIN" "$w/payload/bin/"
  printf '%s\n' "T0=$t0" "PERIOD=$PERIOD" "CNTP=$CNTP" "VCLOCK=$([ "$PEER" = 1 ] && echo peer || echo raw)" \
    "OWN=$own" "K_OWN=$K_OWN" "K_AUX=$K_AUX" "K_PCI=$K_PCI" > "$w/payload/params"
  log "b8 tsync: configuration $cfg (t0=$t0 ms, scenario ${scen#"$S"/}) -> ${d#"$S"/}"
  set +e
  (cd "$S" && env ${env[@]+"${env[@]}"} bash "stock/bringup/${runner[0]}" "${runner[@]:1}" \
     --icount --cntfrq "$CNTFRQ" --log "$logn" --workdir "$w" --payload "$w/payload" \
     --transcript "$d/tsync.transcript" --qemu-volume "$QVOL" --timeout "$tmo" \
     --device-props "scenario=/stageb/${scen#"$S"/}$([ "$PEER" != 1 ] || echo ,tsync-ipc-delay=0)" > "$d/runner.txt" 2>&1)
  rc=$?
  set -e
  local lf=$LOG_DIR/$logn.log ph
  cp "$lf" "$d/serial.log"
  for ph in common own; do
    sed -n "/^b8-tsync: BEGIN $ph\$/,/^b8-tsync: END $ph\$/p" "$lf" | sed '1d;$d' > "$d/$ph.tap"
  done
  find "$d" -maxdepth 1 -name '*.tap' -size 0 -delete
  {
    echo "# kernel problem scan of $logn"
    grep -anE 'BUG:|WARNING:|KASAN|UBSAN|kmemleak: [1-9]|possible circular|inconsistent lock|DMA-API: [a-z]|Oops|Call trace|Kernel panic|refcount_t|list_(add|del) corruption|unreferenced object|Unknown symbol|disagrees about version' "$lf" |
      grep -avE 'DMA-API: (preallocated [0-9]+ debug entries|debugging enabled)' || true
  } > "$d/kernel.txt"
  {
    echo "configuration $cfg: runner exit $rc, $(grep -a '^\[bringup\] verdict' "$lf" || echo 'no verdict')"
    grep -a -E '^b8-tsync: (common|own|rebind)' "$lf" || true
    for ph in common own; do
      [ -f "$d/$ph.tap" ] || { [ "$ph" = own ] && [ "$own" = 0 ] || echo "$ph: MISSING"; continue; }
      echo "$ph: $(grep -c '^ok ' "$d/$ph.tap") ok, $(grep -c '^not ok ' "$d/$ph.tap") not ok, $(grep -c '^Bail out' "$d/$ph.tap") bail out"
    done
    echo "kernel problem lines: $(($(wc -l < "$d/kernel.txt") - 1))"
  } > "$d/summary.txt"
  # the initramfs holds stock modules (a, c): never keep it
  find "$w" -depth -delete
  cat "$d/summary.txt" >&2
  [ "$rc" = 0 ] && [ -f "$d/common.tap" ] && ! grep -qE '^(not ok|Bail out)' "$d"/*.tap &&
    [ "$(($(wc -l < "$d/kernel.txt")))" = 1 ]
}

compare() {
  local out=$B8/compare.txt x y ph bad=0
  {
    echo "# b8 tsync: user-visible output of tsync-abi, byte comparison ($(date -u +%FT%TZ))"
    for ph in common own; do
      for x in a b c; do
        [ -f "$B8/$x/$ph.tap" ] && echo "$ph $x: sha256 $(shasum -a 256 "$B8/$x/$ph.tap" | cut -c1-64) $(grep -c '^ok ' "$B8/$x/$ph.tap") ok $(grep -c '^not ok ' "$B8/$x/$ph.tap") not ok"
      done
    done
    for ph in common own; do
      for x in "a b" "a c" "b c"; do
        y=${x#* }; x=${x% *}
        [ -f "$B8/$x/$ph.tap" ] && [ -f "$B8/$y/$ph.tap" ] || { [ "$ph" = own ] || { echo "$ph $x vs $y: MISSING"; bad=1; }; continue; }
        if diff -u "$B8/$x/$ph.tap" "$B8/$y/$ph.tap" > "$B8/diff.tmp"; then echo "$ph $x vs $y: IDENTICAL"
        else echo "$ph $x vs $y: DIFFERENT"; cat "$B8/diff.tmp"; bad=1; fi
      done
    done
    echo "COMPARE: $([ "$bad" = 0 ] && echo PASS || echo FAIL)"
  } > "$out"
  cp "$out" "$LOG_DIR/$LOGP-compare.log"
  cat "$out" >&2
  return "$bad"
}

[ $# -ge 1 ] || { sed -n '3,/^set -euo/{/^set -euo/!p;}' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
mkdir -p "$B8"
fail=0
for w in "$@"; do
  case "$w" in
    all) for c in a b c; do run_cfg "$c" || fail=1; done; compare || fail=1 ;;
    compare) compare || fail=1 ;;
    a|b|c|bd) run_cfg "$w" || fail=1 ;;
    -h|--help) sed -n '3,/^set -euo/{/^set -euo/!p;}' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown argument $w" ;;
  esac
done
exit "$fail"
