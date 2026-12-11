#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# drivers/psl_vivian_pci/test/run-tests.sh VARIANT MODE [extra run-mainline.sh options]
#
# drv-ipc QEMU tests of psl_vivian_pci + psl_vivian_mbox + psl_liteipc on the mainline stage B
# kernel with vivian-ep (stock/bringup/run-mainline.sh, icount recipe), payload test/payload.
#   VARIANT  base | debug           (out/drivers/mainline[-debug]/ modules, kernel variant)
#   MODE     basic                  probe, msi-test hook (scenario), liteipc/mailbox send paths,
#                                   stall, remove/rescan cycles, unbind/bind, rmmod/reload,
#                                   kmemleak (debug)
#            linkdown               scenario link-down -> send fails, latch, PCI remove ->
#                                   link-up -> rescan -> new binding works
#            topo2                  basic on topology 2 (endpoint behind a switch, 32-bit BARs)
# Environment: CYCLES (remove/rescan cycles, default 3 base / 20 debug), GATE=0|1 (run the
#              120 s domain-2 gating send, default 1), QEMU_VOLUME (default psl-stageb-qemu).
# Logs: logs/p1-drv-ipc-<variant>-<mode>.log (+ transcript in out/bringup/<same name>/),
#       logs/p1-drv-ipc-iatu-<variant>-<mode>.log (iATU writes vs the stock P1-0 baseline).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=../../../env.sh
source "$S/env.sh"

VARIANT=${1:-base}
MODE=${2:-basic}
shift $(( $# >= 2 ? 2 : $# ))
case "$VARIANT" in base|debug) ;; *) die "variant must be base or debug" ;; esac
case "$MODE" in basic|linkdown|topo2) ;; *) die "mode must be basic, linkdown or topo2" ;; esac

NAME=p1-drv-ipc-$VARIANT-$MODE
WORK=$OUT_DIR/bringup/$NAME
mkdir -p "$WORK"
SCEN=$WORK/scenario.txt
# virtual times (ms): the base kernel reaches the payload after ~3 s, debug after ~60 s
if [ "$VARIANT" = base ]; then T0=12; else T0=150; fi
case "$MODE" in
  basic|topo2)
    echo "$((T0 * 1000)) msi-test" > "$SCEN"
    APPEND="drvipc.mode=basic drvipc.msitest=$T0 drvipc.cycles=${CYCLES:-$([ "$VARIANT" = base ] && echo 3 || echo 20)} drvipc.gate=${GATE:-1}"
    ;;
  linkdown)
    LD=$((T0 + 4)); LU=$((T0 + 8))
    printf '%s link-down\n%s link-up\n' "$((LD * 1000))" "$((LU * 1000))" > "$SCEN"
    APPEND="drvipc.mode=linkdown drvipc.linkdown=$LD drvipc.linkup=$LU"
    ;;
esac
TOPO=0
[ "$MODE" = topo2 ] && TOPO=2
TIMEOUT=900
[ "$VARIANT" = debug ] && TIMEOUT=3000

bash "$S/stock/bringup/run-mainline.sh" --variant "$VARIANT" --icount --topo "$TOPO" \
  --log "$NAME" --workdir "$WORK" \
  --modules "$HERE/mainline-$VARIANT.list" --payload "$HERE/payload" \
  --qemu-volume "${QEMU_VOLUME:-psl-stageb-qemu}" \
  --device-props "scenario=/stageb/${SCEN#"$S"/}" \
  --append "$APPEND psl.payload_timeout=$((TIMEOUT - 60))" --timeout "$TIMEOUT" \
  --expect 'drvipc: RESULT pass=[0-9]+ fail=0' \
  --expect 'psl_vivian_pci bound \(mainline target\): 32 MSI vectors' \
  "$@" || rc=$?
rc=${rc:-0}

# iATU programming vs the stock driver (P1-0 baseline on the same device model generation)
BASE_T=$S/logs/p1-infra-p10-baseline.transcript
if [ -f "$WORK/$NAME.transcript" ] && [ -f "$BASE_T" ]; then
  python3 "$HERE/iatu-compare.py" "$BASE_T" "$WORK/$NAME.transcript" \
    > "$LOG_DIR/p1-drv-ipc-iatu-$VARIANT-$MODE.log" 2>&1 || rc2=$?
  tail -n 3 "$LOG_DIR/p1-drv-ipc-iatu-$VARIANT-$MODE.log"
  [ "${rc2:-0}" = 0 ] || rc=${rc2}
fi
exit "$rc"
