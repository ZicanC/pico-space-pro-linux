#!/bin/bash
# Boot test for the virt+copro device tree.
#   usage: boot-test.sh [stock|stagea|stageb] [topo]   (default: stock 0)
# env: QEMU=debian|pinned   debian = qemu-system-aarch64 of psl-stageb-base (default),
#                           pinned = qemu/build-qemu.sh build in docker volume psl-stageb-qemu
#      EP=testdev|vivian    PCI function that sits where the Vivian endpoint is: pci-testdev
#                           (any QEMU) or vivian-ep 1e93:100b (pinned QEMU only);
#                           default: vivian with QEMU=pinned, testdev otherwise
#      MODULES="bd_event hmd_pm copro_pm"  stock modules loaded at the end ("" disables)
#      TIMEOUT=420          hard limit for the QEMU run, seconds
# Logs: logs/p0-dt-boot-<kernel>-topo<N>[-pinned][-vivian].log ; artefacts: out/dts/test/
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../../env.sh"
KIND=${1:-stock}; TOPO=${2:-0}
QEMU=${QEMU:-debian}
case $QEMU in debian) EP=${EP:-testdev};; pinned) EP=${EP:-vivian};; *) die "QEMU=debian|pinned";; esac
[ "$EP" != vivian ] || [ "$QEMU" = pinned ] || die "EP=vivian needs QEMU=pinned (vivian-ep exists only there)"
extra=()
[ "$KIND" != stagea ] || extra+=(-v "$PSL_WORK/stageA:/stagea:ro")
if [ "$QEMU" = pinned ]; then
  docker volume inspect psl-stageb-qemu >/dev/null 2>&1 || die "no docker volume psl-stageb-qemu"
  extra+=(-v psl-stageb-qemu:/qemu-build:ro)
fi
NAME="psl-stageb-dt-boot-$$"
drun --name "$NAME" -e KIND="$KIND" -e TOPO="$TOPO" -e QEMU="$QEMU" -e EP="$EP" -e TIMEOUT="${TIMEOUT:-420}" \
  ${MODULES+-e MODULES="$MODULES"} -e PSL_IN_CONTAINER=1 -e PYTHONDONTWRITEBYTECODE=1 \
  ${extra[@]+"${extra[@]}"} -- bash /stageb/stock/dts/test/in-container/boot-test.sh
