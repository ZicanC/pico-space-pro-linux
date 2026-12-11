#!/usr/bin/env bash
# Collects, from the pinned QEMU source tree and binaries, the facts behind the mechanism
# decision in docs/p1-qemu-build.md (vfio-user client availability, ivshmem BAR layout and IDs,
# icount vs MTTCG, effective compiler flags). Evidence: logs/qemu-build-mechanism-facts.log
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../env.sh
source "$HERE/../../env.sh"
# shellcheck source=../VERSION
source "$HERE/../VERSION"
OUT="$LOG_DIR/qemu-build-mechanism-facts.log"

read -r -d '' IN_CONTAINER <<'EOS' || true
set -euo pipefail
S=/qemu-build/src/qemu-$V
Q=/qemu-build/install/bin/qemu-system-aarch64
sec() { printf '\n== %s\n' "$*"; }
sec "vfio-user client: devices offered by the pinned build ($($Q --version | sed -n 1p))"
$Q -M virt -device help | grep -E '"(vfio-user-pci|vfio-pci|ivshmem-plain|ivshmem-doorbell|vivian-ep)"'
sec "vfio-user client: devices offered by Debian's qemu ($(qemu-system-aarch64 --version | sed -n 1p))"
qemu-system-aarch64 -M virt -device help | grep -E '"(vfio-user-pci|vfio-pci|ivshmem-plain|ivshmem-doorbell)"' || true
qemu-system-aarch64 -M virt -device help | grep -q '"vfio-user-pci"' || echo "(no vfio-user-pci)"
sec "vfio-user client sources in the pinned tree"
ls "$S/hw/vfio-user"
grep -n 'define TYPE_VFIO_USER_PCI' "$S/hw/vfio-user/pci.c"
grep -n -E 'VFIO_USER_(REGION_READ|REGION_WRITE|DMA_MAP|DMA_READ|DMA_WRITE)\b *=' "$S/hw/vfio-user/protocol.h" || true
sec "ivshmem: IDs and BARs (hw/misc/ivshmem-pci.c)"
grep -n -E '#define PCI_(VENDOR|DEVICE)_ID_IVSHMEM|#define IVSHMEM_REG_BAR_SIZE|msix_init_exclusive_bar|pci_register_bar|PCI_BASE_ADDRESS_MEM_(PREFETCH|TYPE_64)|DEFINE_PROP' "$S/hw/misc/ivshmem-pci.c"
grep -rn 'define PCI_VENDOR_ID_REDHAT_QUMRANET' "$S/include/hw/pci/"
grep -c 'msi_init\b' "$S/hw/misc/ivshmem-pci.c" | sed 's/^/msi_init (plain MSI) calls in ivshmem-pci.c: /' || true
sec "icount disables multi-threaded TCG (accel/tcg/tcg-all.c)"
grep -n -B2 -A2 'mttcg_supported && !icount_enabled' "$S/accel/tcg/tcg-all.c"
sec "effective compiler flags of the build"
python3 - <<'PY'
import json, collections
cc = json.load(open("/qemu-build/build/compile_commands.json"))
opt = collections.Counter(); g = 0
for c in cc:
    args = c["command"].split()
    opt.update(a for a in args if a.startswith("-O"))
    g += any(a in ("-g", "-g1", "-g2", "-g3", "-ggdb") for a in args)
print("translation units:", len(cc), "optimisation flags:", dict(opt), "units with -g:", g)
PY
file -b "$Q" | cut -d, -f1-2
EOS

drun -v psl-stageb-qemu:/qemu-build:ro -e V="$QEMU_VERSION" -- bash -c "$IN_CONTAINER" > "$OUT" 2>&1
log "facts: $OUT"
