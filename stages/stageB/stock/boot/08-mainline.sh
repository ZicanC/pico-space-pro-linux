#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# Experiment 08: the common initramfs (../../initramfs) on the two mainline
# 6.12.58 test kernels, with the same virtio I/O payload as experiment a:
#   m-base    out/kernel/base/Image (release 6.12.58-stageb, built by kernel/)
#             + its own modules rpmsg_ns, virtio_rpmsg_bus, virtio_pci(+2),
#               virtio_blk, virtio_console (out/kernel/base/modules)
#   m-stagea  stageA/out/test-kernel/Image (release 6.12.58; virtio_pci,
#             virtio_console, rpmsg are built in) + its virtio_blk.ko, copied
#             to out/stock-boot/m-stagea-mods/ because the builder only takes
#             modules below /stageb, /fw, /fwfs
#
#   08-mainline.sh [base|stagea ...]
# Logs: logs/p0-stock-boot-08-m-base.log, logs/p0-stock-boot-08-m-stagea.log
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

want=" ${*:-base stagea} "

if [[ "$want" == *" base "* ]]; then
  K="$OUT_DIR/kernel/base"
  [ -f "$K/Image" ] || die "missing $K/Image (kernel/build-kernel.sh)"
  list="$O/lists/m-base.list"
  { echo "# out/kernel/base/modules in modules/load-order.txt order"
    sed 's|^|/stageb/out/kernel/base/modules/|' "$K/modules/load-order.txt"; } > "$list"
  io=(); while IFS= read -r l; do io+=("$l"); done < <(virtio_io_files m-base)
  EXP_KERNEL="$K/Image" EXP_TIMEOUT=180 run_exp 08-m-base "$list" "$B/payloads/a-gki-virtio" "" "${io[@]}" -device virtio-rng-pci
  virtio_io_check m-base "$LOG_DIR/p0-stock-boot-08-m-base.log"
fi

if [[ "$want" == *" stagea "* ]]; then
  K="$PSL_WORK/stageA/out/test-kernel"
  [ -f "$K/Image" ] || die "missing $K/Image"
  mkdir -p "$O/m-stagea-mods"
  cp "$K/mods/lib/modules/6.12.58/kernel/drivers/block/virtio_blk.ko" "$O/m-stagea-mods/"
  list="$O/lists/m-stagea.list"
  echo "/stageb/out/stock-boot/m-stagea-mods/virtio_blk.ko" > "$list"
  io=(); while IFS= read -r l; do io+=("$l"); done < <(virtio_io_files m-stagea)
  EXP_KERNEL="$K/Image" EXP_TIMEOUT=180 run_exp 08-m-stagea "$list" "$B/payloads/a-gki-virtio" "" "${io[@]}" -device virtio-rng-pci
  virtio_io_check m-stagea "$LOG_DIR/p0-stock-boot-08-m-stagea.log"
fi
