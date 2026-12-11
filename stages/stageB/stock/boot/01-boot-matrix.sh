#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# Experiment 1: boot the stock GKI Image in QEMU virt (TCG) with different
# machine / CPU / command line settings and record what each one changes.
#
#   01-boot-matrix.sh [variant ...]      (no argument: all variants + nodefaults-check)
#
# Logs:    logs/p0-stock-boot-01-<variant>.log   (full serial log incl. dmesg)
# Summary: logs/p0-stock-boot-01-matrix.log      (one line per variant)
source "$(dirname "${BASH_SOURCE[0]}")/../../env.sh"
B="$STAGEB_DIR/stock/boot"
O="$OUT_DIR/stock-boot"
mkdir -p "$O"

"$STAGEB_DIR/initramfs/build-initramfs.sh" -o "$O/smoke.cpio.gz" -p "$B/payloads/smoke"
# same image with an Android-style bootconfig trailer (variant "bootconfig")
drun -- python3 /stageb/stock/boot/mkbootconfig.py /stageb/out/stock-boot/smoke.cpio.gz \
  /stageb/out/stock-boot/smoke-bootconfig.cpio.gz 'androidboot.hardware = "qcom"' 'androidboot.psl_test = "1"'

# name | machine | cpu | mem | timeout | initrd | NO_DEFAULT_CMDLINE | append | extra qemu args
VARIANTS='
default|virt,gic-version=3|max|2G|120|smoke|0||
gic-default|virt|max|2G|120|smoke|0||
gic2|virt,gic-version=2|max|2G|120|smoke|0||
its-off|virt,gic-version=3,its=off|max|2G|120|smoke|0||
highmem-off|virt,gic-version=3,highmem=off|max|2G|120|smoke|0||
el2|virt,gic-version=3,virtualization=on|max|2G|180|smoke|0||
el3|virt,gic-version=3,secure=on|max|2G|120|smoke|0||
mte|virt,gic-version=3,mte=on|max|2G|180|smoke|0||
cpu-a53|virt,gic-version=3|cortex-a53|2G|120|smoke|0||
cpu-a76|virt,gic-version=3|cortex-a76|2G|120|smoke|0||
cpu-n2|virt,gic-version=3|neoverse-n2|2G|120|smoke|0||
mem-512m|virt,gic-version=3|max|512M|120|smoke|0||
no-cmdline|virt,gic-version=3|max|2G|120|smoke|1||
console-only|virt,gic-version=3|max|2G|120|smoke|1|console=ttyAMA0|
bootconfig|virt,gic-version=3|max|2G|120|smoke-bootconfig|0||
end-reboot|virt,gic-version=3|max|2G|120|smoke|0|psl.end=reboot|
end-halt|virt,gic-version=3|max|2G|30|smoke|0|psl.end=halt|
crash|virt,gic-version=3|max|2G|120|smoke|0|smoke.action=crash|
crash-panic5|virt,gic-version=3|max|2G|120|smoke|0|smoke.action=crash panic=5|
crash-reset-allowed|virt,gic-version=3|max|2G|30|smoke|0|smoke.action=crash|-action reboot=reset
'

SUMMARY="$LOG_DIR/p0-stock-boot-01-matrix.log"
want=" $* "
while IFS='|' read -r name machine cpu mem tmo initrd nodef append extra; do
  [ -n "$name" ] || continue
  [ $# -eq 0 ] || [[ "$want" == *" $name "* ]] || continue
  # shellcheck disable=SC2086
  NO_DEFAULT_CMDLINE=$nodef "$B/run-qemu.sh" -i "$O/$initrd.cpio.gz" -l "$LOG_DIR/p0-stock-boot-01-$name.log" -t "$tmo" \
    -M "$machine" -c "$cpu" -m "$mem" -a "$append" -- $extra || true
done <<< "$VARIANTS"

# Why run-qemu.sh passes -nodefaults: without it QEMU adds a default virtio NIC whose
# option ROM the Debian package does not ship, and refuses to start.
if [ $# -eq 0 ] || [[ "$want" == *" nodefaults-check "* ]]; then
  drun -- bash -c 'echo "[check] qemu-system-aarch64 -M virt,gic-version=3 -cpu max -m 256M -display none -serial none -monitor none -S   (no -nodefaults)"
    timeout 5 qemu-system-aarch64 -M virt,gic-version=3 -cpu max -m 256M -display none -serial none -monitor none -S 2>&1
    echo "[check] exit=$?"; echo "[check] virtio option ROMs in /usr/share/qemu: $(ls /usr/share/qemu | grep -c -E "^(efi|pxe)-virtio") "' \
    > "$LOG_DIR/p0-stock-boot-01-nodefaults-check.log" 2>&1 || true
  cat "$LOG_DIR/p0-stock-boot-01-nodefaults-check.log"
fi

# The summary is always rebuilt from the per-variant logs that exist.
: > "$SUMMARY"
while IFS='|' read -r name machine cpu mem tmo initrd nodef append extra; do
  [ -n "$name" ] || continue
  log="$LOG_DIR/p0-stock-boot-01-$name.log"
  [ -f "$log" ] || continue
  rc=$(sed -n 's/^\[run-qemu\] exit=\([0-9]*\) .*/\1/p' "$log")
  wall=$(sed -n 's/^\[run-qemu\] exit=.* wall=//p' "$log")
  up=$(sed -n 's/^uptime_at_init=//p' "$log" | head -1)
  facts=""
  has() { grep -aq -- "$1" "$log"; }
  has 'GICv3:' && facts+="GICv3 "
  has 'GICv2m:' && facts+="GICv2m "
  has 'ITS \[mem' && facts+="ITS "
  has 'KernelAddressSanitizer initialized' && facts+="KASAN-on "
  has 'All CPU(s) started at EL2' && facts+="EL2 "
  has 'All CPU(s) started at EL1' && facts+="EL1 "
  has 'Protected .*VHE mode initialized' && facts+="pKVM "
  has 'Kernel panic' && facts+="PANIC "
  has 'psl-init: done' && facts+="init-done "
  has 'reboot: Power down' && facts+="power-down "
  has 'reboot: Restarting system' && facts+="restart "
  nboots=$(grep -ac '^\[.*Booting Linux on physical CPU' "$log" || true)   # console lines only
  printf '%-20s exit=%-3s wall=%-7s uptime_at_init=%-5s boots=%s machine=%s cpu=%s mem=%s append="%s" extra="%s" facts: %s\n' \
    "$name" "$rc" "$wall" "${up:--}" "$nboots" "$machine" "$cpu" "$mem" "$append" "$extra" "$facts" >> "$SUMMARY"
done <<< "$VARIANTS"
cat "$SUMMARY"
