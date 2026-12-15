#!/bin/bash
# Compares the machine-generated virt device tree of Debian's QEMU (psl-stageb-base) with the
# pinned QEMU build (docker volume psl-stageb-qemu), for the machine options of virt-copro.dtb.
# Output: logs/p0-dt-qemu-compare.log (scratch dumps in out/dts/qemu-compare/ are deleted)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../../env.sh"
stageb_docker_gate "固定版本 QEMU 的机器 DTB：out/macos/qemu-system-aarch64 -machine virt,gic-version=3,dumpdtb=pin.dtb -cpu max -smp 2 -m 2G -display none -nic none（dtc 反编译：brew install dtc）"
docker volume inspect psl-stageb-qemu >/dev/null 2>&1 || die "no docker volume psl-stageb-qemu"
drun -v psl-stageb-qemu:/qemu-build:ro -e PYTHONDONTWRITEBYTECODE=1 -- bash -c '
set -euo pipefail
O=/stageb/out/dts/qemu-compare; mkdir -p "$O"; cd "$O"; rm -f ./*.dtb
DEB=qemu-system-aarch64; PIN=/qemu-build/install/bin/qemu-system-aarch64
A="-cpu max -smp 2 -m 2G -display none -nic none"
echo "## debian: $($DEB --version | head -1); $($DEB -machine help | grep "^virt ")"
echo "## pinned: $($PIN --version | head -1); $($PIN -machine help | grep "^virt ")"
$DEB -machine virt,gic-version=3,dumpdtb=deb.dtb $A >/dev/null 2>&1 || true
$PIN -machine virt,gic-version=3,dumpdtb=pin.dtb $A >/dev/null 2>&1 || true
$PIN -machine virt-10.0,gic-version=3,dumpdtb=pin-virt10.dtb $A >/dev/null 2>&1 || true
$PIN -machine virt,gic-version=3,dumpdtb=pin-nodefaults.dtb $A -nodefaults >/dev/null 2>&1 || true
ls -l ./*.dtb | sed "s/^/   /"
d() { echo "--- $1 vs $2 (seeds ignored)"; python3 /stageb/stock/dts/dtdiff.py "$1" "$2" | grep -v -E "kaslr-seed|rng-seed" || true; }
d deb.dtb pin.dtb
d deb.dtb pin-virt10.dtb
d pin.dtb pin-nodefaults.dtb
rm -f ./*.dtb   # the log is the evidence; the 1 MiB dumps are not kept
' 2>&1 | tee "$LOG_DIR/p0-dt-qemu-compare.log"
