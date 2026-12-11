#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# p1-dm-virtio evidence runs (VIRTIO layer of vivian-ep), private volume only.
#
#   qemu/wip/virtio/run-evidence.sh mock     private overlay with the CORE mocks
#                                            (qemu/wip/virtio/overlay, mock/core-*.c):
#                                            build + qtest-vivian-virtio (kick=ring, kick=hook)
#   qemu/wip/virtio/run-evidence.sh int      qemu/wip/virtio/overlay-int = fresh snapshot of the
#                                            CORE WIP tree (qemu/wip/core/overlay) + the VIRTIO
#                                            files: build + both qtests + stock-kernel runs
#                                            (default, LiteRPC name query x2, a55-gate=hs sync path)
#   qemu/wip/virtio/run-evidence.sh all      both
#
# Logs: logs/p1-dm-virtio-*.log (+ .transcript for the stock runs). Nothing outside
# qemu/wip/virtio, logs/p1-dm-virtio-* and the runner's work dirs out/bringup/p1-dm-virtio-*
# is written; the CORE tree is only read.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=../../../env.sh
source "$S/env.sh"
cd "$S"

VOL=psl-stageb-qemu-virtio
MINE=(vivian-rsc.c vivian-rsc.h vivian-vq.c vivian-vq.h vivian-rpmsg.c vivian-rpmsg.h
      mock/vivian-rpmsg-mock.c)
WHAT="${1:-all}"

build() {   # build <overlay dir (relative to S)> <log name>
  QEMU_VOLUME=$VOL QEMU_OVERLAY="$1" QEMU_BUILD_LOG="logs/$2.log" qemu/build-qemu.sh >/dev/null 2>&1 \
    || { tail -30 "logs/$2.log" >&2; die "build of $1 failed (logs/$2.log)"; }
  if grep -E "(error|warning):" "logs/$2.log" >&2; then die "warnings in logs/$2.log"; fi
  log "built $1 -> logs/$2.log"
}

qtest() {   # qtest <log name> <header> [args...]
  local name=$1 hdr=$2; shift 2
  { echo "# $hdr, $(date -u +%FT%TZ)"
    QEMU_VOLUME=$VOL timeout 900 python3 qemu/test/qtest-vivian-virtio.py "$@" 2>&1; } \
    > "logs/$name.log" || true
  log "$(tail -1 "logs/$name.log")  (logs/$name.log)"
}

stock() {   # stock <log name> [run-stock args...]
  local name=$1; shift
  stock/bringup/run-stock.sh --icount --qemu-volume $VOL --log "$name" --timeout 600 \
    --transcript "logs/$name.transcript" "$@" >/dev/null 2>&1 || true
  log "$(grep -a '^\[bringup\] verdict' "logs/$name.log")  (logs/$name.log)"
  rm -rf "out/bringup/$name"      # initramfs copies with stock modules
}

docker volume inspect $VOL >/dev/null 2>&1 || qemu/build-qemu.sh clone $VOL

if [ "$WHAT" = mock ] || [ "$WHAT" = all ]; then
  build qemu/wip/virtio/overlay p1-dm-virtio-build-mock
  hdr="qtest on private volume $VOL, overlay qemu/wip/virtio/overlay (CORE mocks mock/core-*.c)"
  qtest p1-dm-virtio-qtest-mock-ring "$hdr, kick=ring"
  qtest p1-dm-virtio-qtest-mock-hook "$hdr, kick=hook" --kick=hook
fi

if [ "$WHAT" = int ] || [ "$WHAT" = all ]; then
  INT=qemu/wip/virtio/overlay-int
  rm -rf "$INT"; mkdir -p "$INT"
  cp -a qemu/wip/core/overlay/. "$INT/"
  for f in "${MINE[@]}"; do cp "qemu/wip/virtio/overlay/hw/misc/vivian/$f" "$INT/hw/misc/vivian/$f"; done
  snap=$( (cd qemu/wip/core/overlay && find . -type f -print0 | sort -z | xargs -0 sha256sum) \
          | sha256sum | cut -c1-16)
  build "$INT" p1-dm-virtio-build-int
  hdr="qtest on private volume $VOL, overlay $INT = CORE WIP snapshot (tree sha $snap) + VIRTIO files"
  qtest p1-dm-virtio-qtest-int-ring "$hdr, kick=ring" --out /stageb/qemu/wip/virtio/out-int
  qtest p1-dm-virtio-qtest-int-hook "$hdr, kick=hook" --kick=hook --out /stageb/qemu/wip/virtio/out-int
  stock p1-dm-virtio-stock-int --wait 60
  stock p1-dm-virtio-stock-int-ns --wait 12 \
    --device-props scenario=/stageb/qemu/wip/virtio/stock-ns.scenario
  stock p1-dm-virtio-stock-int-ns-b --wait 12 \
    --device-props scenario=/stageb/qemu/wip/virtio/stock-ns.scenario
  stock p1-dm-virtio-stock-int-sync --wait 12 --append psl.settle=1500 --device-props a55-gate=hs
  a=$(sha256sum logs/p1-dm-virtio-stock-int-ns.transcript | cut -d' ' -f1)
  b=$(sha256sum logs/p1-dm-virtio-stock-int-ns-b.transcript | cut -d' ' -f1)
  log "stock ns transcripts: $a / $b -> $([ "$a" = "$b" ] && echo identical || echo DIFFERENT)"
fi
