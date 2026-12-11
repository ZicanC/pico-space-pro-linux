#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# drivers/psl_vivian_pci/test/run-tests.sh VARIANT MODE [extra run-mainline.sh options]
#
# drv-ipc QEMU tests of psl_vivian_pci + psl_vivian_mbox + psl_liteipc on the mainline stage B
# kernel with vivian-ep (stock/bringup/run-mainline.sh, icount recipe), payload test/payload.
#   VARIANT  base | debug           mainline kernel variant + out/drivers/mainline[-debug]/ modules
#            stock                  stock GKI kernel (stock/bringup/run-stock.sh) + out/drivers/stock/
#                                   modules (iatu_strict=1)
#   MODE     basic                  probe, handshake, msi-test hook, liteipc/mailbox send paths
#                                   in register and memory mode, AP stall, device ipc-stall,
#                                   V->AP ring receive (suspend request, heartbeat) through
#                                   liteipc, remove/rescan cycles, unbind/bind, rmmod/reload,
#                                   kmemleak (debug)
#            linkdown               scenario link-down -> send fails, latch, PCI remove ->
#                                   link-up -> rescan -> new binding works
#            topo2                  basic on topology 2 (endpoint behind a switch, 32-bit BARs)
#            gate                   device hs-delay=20 s: a domain-2 send issued before the
#                                   handshake waits for it, then goes out in memory mode
#            ringfull               device ipc-stall in memory mode: ring 3 fills (253), the
#                                   254th send times out; recovery after ipc-stall off
#            hsdup                  device hs-retry=1 ms: repeated handshake requests
# Environment: CYCLES (remove/rescan cycles, default 3 base / 20 debug),
#              QEMU_VOLUME (default psl-stageb-qemu).
# Logs: logs/p1-drv-ipc-<variant>-<mode>.log (+ transcript in out/bringup/<same name>/),
#       logs/p1-drv-ipc-iatu-<variant>-<mode>.log (iATU writes vs the stock reference transcript).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=../../../env.sh
source "$S/env.sh"

VARIANT=${1:-base}
MODE=${2:-basic}
shift $(( $# >= 2 ? 2 : $# ))
case "$VARIANT" in base|debug|stock) ;; *) die "variant must be base, debug or stock" ;; esac
case "$MODE" in basic|linkdown|topo2|gate|ringfull|hsdup) ;; *) die "mode must be basic, linkdown, topo2, gate, ringfull or hsdup" ;; esac

NAME=p1-drv-ipc-$VARIANT-$MODE
WORK=$OUT_DIR/bringup/$NAME
mkdir -p "$WORK"
SCEN=$WORK/scenario.txt
# virtual times (ms): the base kernel reaches the payload after ~3 s, debug after ~60 s
if [ "$VARIANT" = debug ]; then T0=150; else T0=12; fi
PROPS=""
case "$MODE" in
  basic|topo2)
    # gaps between scenario events: the debug kernel needs far more virtual time per step
    # (after msi-test the payload needs ~8 s of virtual time on base: five sends with 1.5 s
    # reply waits; the device ipc-stall must not start before they are done)
    if [ "$VARIANT" = debug ]; then G=60; else G=20; fi
    ST=$((T0 + G)); HB=$((T0 + G + 4 + G / 2))
    {
      echo "$((T0 * 1000)) msi-test"
      echo "$((ST * 1000)) ipc-stall on"
      echo "$(((ST + 3) * 1000)) ipc-stall off"
      echo "$((HB * 1000)) heartbeat on"
      echo "$(((HB + 1) * 1000)) suspend"
      echo "$(((HB + 20) * 1000)) heartbeat off"
    } > "$SCEN"
    APPEND="drvipc.mode=basic drvipc.msitest=$T0 drvipc.ipcstall=$ST drvipc.heartbeat=$HB drvipc.cycles=${CYCLES:-$([ "$VARIANT" = debug ] && echo 20 || echo 3)}"
    ;;
  gate)
    echo "# no events (the device property hs-delay delays the handshake)" > "$SCEN"
    PROPS=",hs-delay=20000"
    APPEND="drvipc.mode=gate drvipc.hsdelay=20"
    ;;
  ringfull)
    printf '%s ipc-stall on\n%s ipc-stall off\n' "$((T0 * 1000))" "$(((T0 + 5) * 1000))" > "$SCEN"
    APPEND="drvipc.mode=ringfull drvipc.stallon=$T0 drvipc.stalloff=$((T0 + 5))"
    ;;
  hsdup)
    echo "# no events (device property hs-retry=1)" > "$SCEN"
    PROPS=",hs-retry=1"
    APPEND="drvipc.mode=hsdup"
    ;;
  linkdown)
    LD=$((T0 + 4)); LU=$((T0 + 8))
    printf '%s link-down\n%s link-up\n' "$((LD * 1000))" "$((LU * 1000))" > "$SCEN"
    APPEND="drvipc.mode=linkdown drvipc.linkdown=$LD drvipc.linkup=$LU"
    ;;
esac
TOPO=0
[ "$MODE" = topo2 ] && TOPO=2
# virtual-clock reader for the payload (scenario times are QEMU virtual time)
drun -- gcc -static -O2 -Wall -Wextra -o "/stageb/${WORK#"$S"/}/vclock" "/stageb/${HERE#"$S"/}/vclock.c"

TIMEOUT=900
[ "$VARIANT" = debug ] && TIMEOUT=3000

if [ "$VARIANT" = stock ]; then
  APPEND="$APPEND drvipc.rmem=1"     # stock DTB: endpoint node with memory-region (p0-dt.md)
  RUNNER=(bash "$S/stock/bringup/run-stock.sh" --modules "$HERE/stock.list")
else
  RUNNER=(bash "$S/stock/bringup/run-mainline.sh" --variant "$VARIANT" --modules "$HERE/mainline-$VARIANT.list")
fi
"${RUNNER[@]}" --icount --topo "$TOPO" \
  --log "$NAME" --workdir "$WORK" --payload "$HERE/payload" --payload-bin "$WORK/vclock" \
  --qemu-volume "${QEMU_VOLUME:-psl-stageb-qemu}" \
  --device-props "scenario=/stageb/${SCEN#"$S"/}$PROPS" \
  --append "$APPEND psl.payload_timeout=$((TIMEOUT - 60))" --timeout "$TIMEOUT" \
  --expect 'drvipc: RESULT pass=[0-9]+ fail=0' \
  --expect 'psl_vivian_pci bound \((mainline|stock) target\): 32 MSI vectors' \
  "$@" || rc=$?
rc=${rc:-0}

# iATU programming vs the stock driver: reference = stock P1-0 stack recorded on the same QEMU
# build (logs/p1-drv-ipc-stock-ref.transcript, stock/bringup/run-stock.sh --icount); override
# with IATU_REF=<transcript>
BASE_T=${IATU_REF:-$S/logs/p1-drv-ipc-stock-ref.transcript}
if [ -f "$WORK/$NAME.transcript" ] && [ -f "$BASE_T" ]; then
  python3 "$HERE/iatu-compare.py" "$BASE_T" "$WORK/$NAME.transcript" \
    > "$LOG_DIR/p1-drv-ipc-iatu-$VARIANT-$MODE.log" 2>&1 || rc2=$?
  tail -n 3 "$LOG_DIR/p1-drv-ipc-iatu-$VARIANT-$MODE.log"
  [ "${rc2:-0}" = 0 ] || rc=${rc2}
fi
exit "$rc"
