#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# run-fix.sh - P3 fix verification runs (key: fix). One deterministic boot (--icount) of
# configuration a (stock GKI + stock modules + testctl), b (mainline 6.12.58-stageb + clean-room),
# bd (b, debug kernel) or c (stock GKI + clean-room, ACK route) with the payload
# drivers/test/p3/fix/payloads/<P>/run.sh (+ payloads/lib.sh) and optionally the vivian-ep
# scenario file drivers/test/p3/fix/scen/<S>.txt. Derived from the P3 fault harness
# (out/faults/run-fault.sh, key faults).
#
#   drivers/test/p3/fix/run-fix.sh CFG PAYLOAD [SCEN|-] [extra device props]
#   env: FAPPEND (extra kernel command line), FTIMEOUT (QEMU wall-clock limit, default 1500),
#        FIX_TAG (suffix of the run name), QEMU_VOLUME (default psl-stageb-qemu)
#
# Log: logs/p3-fix-<CFG>-<PAYLOAD>[-<SCEN>][-<TAG>].log; run dir out/p3/fix/runs/<same name>/
# (t.transcript with virtual time stamps, serial.log copy, rc.txt).
set -euo pipefail
S="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
source "$S/env.sh"
F=$S/drivers/test/p3/fix
CFG=$1 PL=$2 SC=${3:--} XP=${4:-}
NAME="$CFG-$PL"; [ "$SC" = - ] || NAME="$NAME-$SC"; [ -z "${FIX_TAG:-}" ] || NAME="$NAME-$FIX_TAG"
RUN=$S/out/p3/fix/runs/$NAME
WORK=$S/out/p3/fix/work/$NAME
rm -rf "$RUN" "$WORK"; mkdir -p "$RUN" "$WORK"
cp -a "$F/payloads/$PL" "$WORK/payload"
cp "$F/payloads/lib.sh" "$WORK/payload/lib.sh"
mkdir -p "$WORK/payload/bin"
[ -x "$S/out/p3/fix/bin/ft" ] || die "build out/p3/fix/bin/ft first (drivers/test/p3/fix/build-ft.sh)"
cp "$S/out/p3/fix/bin/ft" "$S/out/p3/a/payload/cli-ref/bin/p3-simctl" "$S/out/p3/a/payload/cli-ref/bin/copro-cli" \
   "$S/out/p3/a/payload/abi/bin/abi-tests" "$WORK/payload/bin/"
props="transcript-vtime=on"
[ "$SC" = - ] || props="$props,scenario=/stageb/drivers/test/p3/fix/scen/$SC.txt"
[ -z "$XP" ] || props="$props,$XP"
common=(--icount --log "p3-fix-$NAME" --payload "$WORK/payload" --workdir "$WORK"
        --transcript "$RUN/t.transcript" --qemu-volume "${QEMU_VOLUME:-psl-stageb-qemu}" --device-props "$props")
TMO=${FTIMEOUT:-1500}
case "$CFG" in
  b)  runner=run-mainline.sh; extra=(--variant base --modules "$S/out/drivers/mainline/base/modules.list" --timeout "$TMO" --append "cma=64M psl.ut.wait=30${FAPPEND:+ $FAPPEND}") ;;
  bd) runner=run-mainline.sh; extra=(--variant debug --modules "$S/out/drivers/mainline/debug/modules.list" --timeout "${FTIMEOUT:-3600}" --append "cma=64M psl.ut.wait=30${FAPPEND:+ $FAPPEND}") ;;
  c)  runner=run-stock.sh; extra=(--modules "$S/out/drivers/stock/modules.list" --timeout "$TMO" --append "psl.ut.wait=30${FAPPEND:+ $FAPPEND}") ;;
  a)  runner=run-stock.sh; extra=(--modules "$S/out/p3/a/payload/modules-a.list" --timeout "$TMO" --append "psl.ut.wait=30${FAPPEND:+ $FAPPEND}") ;;
  *) die "CFG a|b|bd|c" ;;
esac
log "run-fix: $NAME"
set +e
(cd "$S" && bash "stock/bringup/$runner" "${common[@]}" "${extra[@]}")
rc=$?
set -e
cp "$S/logs/p3-fix-$NAME.log" "$RUN/serial.log" 2>/dev/null || true
rm -rf "$WORK"
echo "rc=$rc" > "$RUN/rc.txt"
log "run-fix: $NAME rc=$rc"
exit $rc
