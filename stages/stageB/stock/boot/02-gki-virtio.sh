#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# Experiment a: load the GKI modules rpmsg_ns, virtio_rpmsg_bus, virtio_pci (+ its
# two helper modules), virtio_blk and virtio_console into the stock kernel and
# use them with QEMU virtio-pci devices:
#   vda  read-only disk = tar archive made here        (host -> guest files)
#   vdb  writable disk, the guest writes a tar archive (guest -> host files)
#   hvc0 virtconsole and a named virtserialport, both to files on the host
#   virtio-rng-pci: no driver in this kernel (CONFIG_HW_RANDOM_VIRTIO is not set)
#
# Log: logs/p0-stock-boot-a-gki-virtio.log (the host-side checks are appended)
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

io=(); while IFS= read -r l; do io+=("$l"); done < <(virtio_io_files a)
run_exp a-gki-virtio "$B/lists/a-gki-virtio.list" "$B/payloads/a-gki-virtio" "" "${io[@]}" -device virtio-rng-pci
virtio_io_check a "$LOG_DIR/p0-stock-boot-a-gki-virtio.log"
