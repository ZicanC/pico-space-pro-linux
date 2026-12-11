#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# run-load.sh - load / unload test of psl_vivian_virtio and psl_virtio_rpmsg_bus
# with the REAL stage B modules (whatever state drivers/build.sh mainline left
# in out/drivers/mainline/) on the mainline kernel:
#   nodev: no vivian-ep (registrations only, nothing probes)
#   dev:   vivian-ep at 0000:00:02.0 (default device model build); reports what
#          the transport does with the endpoint at the current B1/B2a state
#
#   test/run-load.sh [nodev|dev|both] [runner options...]
# Logs: logs/p1-drv-virtio-load-{nodev,dev}.log; verdict = runner PASS +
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
{
  echo "# run-load.sh: real stage B modules, mainline base"
  echo "/stageb/out/kernel/base/modules/rpmsg_ns.ko"
  for m in psl_virtio_rpmsg_bus psl_vivian_pci psl_vivian_mbox psl_liteipc psl_vivian_virtio; do
    [ -f "$M/$m/$m.ko" ] || die "missing $M/$m/$m.ko (drivers/build.sh mainline)"
    echo "/stageb/out/drivers/mainline/$m/$m.ko"
  done
} > "$W/modules.list"
rc=0
for k in nodev dev; do
  [ "$WHAT" = both ] || [ "$WHAT" = "$k" ] || continue
  extra=(); [ "$k" = nodev ] && extra=(--no-device)
  "$S/stock/bringup/run-mainline.sh" --icount ${extra[@]+"${extra[@]}"} --modules "$W/modules.list" \
    --payload "$HERE/payload-load" --log "p1-drv-virtio-load-$k" --workdir "$W/run-$k" \
    --expect 'LOADTEST-RESULT: PASS' "$@" || rc=$?
  grep -a -E 'LOADTEST: FAIL|LOADTEST-RESULT|loadtest: log: .*psl_vivian_virtio' "$LOG_DIR/p1-drv-virtio-load-$k.log" | head -20 || true
done
exit "$rc"
