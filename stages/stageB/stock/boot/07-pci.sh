#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# Experiment 07: PCI on the stock kernel in QEMU virt (no modules needed: the
# generic ECAM host driver, PCIe port services, xhci-pci are built in).
#   - ECAM host bridge and enumeration of standard QEMU PCI devices
#   - BAR placement: ivshmem-plain has one 64-bit prefetchable BAR2 whose size is
#     the size of its memory backend -> 128 MiB (the size of Vivian's BAR4) and
#     512 MiB
#   - MSI: qemu-xhci with msi=on,msix=off offers plain (multi-message) MSI;
#     the built-in xhci-pci driver asks for up to num_online_cpus()+1 vectors
#   - virtio-rng-pci: enumerated, but no driver in this kernel
# Variants: GICv3+ITS (default machine), highmem=off (no 64-bit MMIO window),
# GICv2+v2m, GICv3 without ITS (no MSI controller at all).
#
#   07-pci.sh [variant ...]
# Logs: logs/p0-stock-boot-07-pci-<variant>.log
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

DEVICES=(
  -object memory-backend-ram,id=shm128,size=128M -device ivshmem-plain,memdev=shm128
  -object memory-backend-ram,id=shm512,size=512M -device ivshmem-plain,memdev=shm512
  -device virtio-rng-pci
)
# name | machine | xhci options.  "its-off-msi": QEMU itself refuses msi=on when
# the machine has no MSI controller (kept as evidence; the run ends at once).
VARIANTS='
gicv3|virt,gic-version=3|msi=on,msix=off
highmem-off|virt,gic-version=3,highmem=off|msi=on,msix=off
gicv2m|virt,gic-version=2|msi=on,msix=off
its-off-msi|virt,gic-version=3,its=off|msi=on,msix=off
its-off|virt,gic-version=3,its=off|msi=auto,msix=off
'
want=" $* "
while IFS='|' read -r name machine xhci; do
  [ -n "$name" ] || continue
  [ $# -eq 0 ] || [[ "$want" == *" $name "* ]] || continue
  EXP_TIMEOUT=120 EXP_MACHINE=$machine run_exp "07-pci-$name" "" "$B/payloads/pci" "" \
    "${DEVICES[@]}" -device "qemu-xhci,$xhci"
done <<< "$VARIANTS"
