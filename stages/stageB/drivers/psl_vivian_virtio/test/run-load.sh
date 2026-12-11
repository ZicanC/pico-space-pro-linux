#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# run-load.sh - load / unload test of psl_vivian_virtio and psl_virtio_rpmsg_bus
# with the REAL stage B modules (whatever state drivers/build.sh mainline left
# in out/drivers/mainline/) on the mainline kernel:
#   nodev: no vivian-ep (registrations only, nothing probes)
#   dev:   vivian-ep at 0000:00:02.0 (default device model build); reports what
#          the transport does with the endpoint at the current B1/B2a state
#   stock-dev: the same on the STOCK kernel with out/drivers/stock/ and the
#          signed stock rpmsg_ns.ko + virtio_rpmsg_bus.ko (target (c) of P3)
#
#   test/run-load.sh [nodev|dev|stock-dev|both|all] [runner options...]
# (both = nodev + dev, all = the three). Logs:
# logs/p1-drv-virtio-load-{nodev,dev,stock-dev}.log; verdict = runner PASS +
# "LOADTEST-RESULT: PASS".
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=../../../env.sh
source "$S/env.sh"
WHAT=${1:-both}; [ $# -gt 0 ] && shift
W=$OUT_DIR/drivers/test-drv-virtio/load
mkdir -p "$W"
M=$OUT_DIR/drivers/mainline
K=$OUT_DIR/drivers/stock
{
  echo "# run-load.sh: real stage B modules, stock kernel + signed rpmsg bus"
  echo "/fwfs/system_dlkm/lib/modules/rpmsg_ns.ko"
  echo "/fwfs/system_dlkm/lib/modules/virtio_rpmsg_bus.ko"
  for m in psl_vivian_pci psl_vivian_mbox psl_liteipc psl_vivian_virtio; do
    [ -f "$K/$m/$m.ko" ] || die "missing $K/$m/$m.ko (drivers/build.sh stock)"
    echo "/stageb/out/drivers/stock/$m/$m.ko"
  done
} > "$W/modules-stock.list"
{
  echo "# run-load.sh: real stage B modules, mainline base"
  echo "/stageb/out/kernel/base/modules/rpmsg_ns.ko"
  for m in psl_virtio_rpmsg_bus psl_vivian_pci psl_vivian_mbox psl_liteipc psl_vivian_virtio; do
    [ -f "$M/$m/$m.ko" ] || die "missing $M/$m/$m.ko (drivers/build.sh mainline)"
    echo "/stageb/out/drivers/mainline/$m/$m.ko"
  done
} > "$W/modules.list"
rc=0
for k in nodev dev stock-dev; do
  case "$WHAT" in "$k"|all) ;; both) [ "$k" != stock-dev ] || continue ;; *) continue ;; esac
  extra=(); [ "$k" = nodev ] && extra=(--no-device)
  runner=run-mainline.sh list=$W/modules.list
  [ "$k" = stock-dev ] && { runner=run-stock.sh; list=$W/modules-stock.list; }
  "$S/stock/bringup/$runner" --icount ${extra[@]+"${extra[@]}"} --modules "$list" \
    --payload "$HERE/payload-load" --log "p1-drv-virtio-load-$k" --workdir "$W/run-$k" \
    --expect 'LOADTEST-RESULT: PASS' "$@" || rc=$?
  grep -a -E 'LOADTEST: FAIL|LOADTEST-RESULT|loadtest: log: .*psl_vivian_virtio' "$LOG_DIR/p1-drv-virtio-load-$k.log" | head -20 || true
done
exit "$rc"
