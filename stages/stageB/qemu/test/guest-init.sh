#!/bin/sh
# SPDX-License-Identifier: MIT
# /init of the smoke-test initramfs (busybox ash, no devtmpfs needed).
# Prints what the guest sees of the vivian-ep device, touches its BARs, powers off.
# Every result line starts with "SMOKE: " so the host script can grep the serial log.
export PATH=/bin
mount -t proc proc /proc
mount -t sysfs sysfs /sys

say() { echo "SMOKE: $*"; }
finish() { say "$1"; sync; poweroff -f; sleep 60; }

say "kernel $(uname -r) $(uname -m)"
say "cmdline $(cat /proc/cmdline)"

DEV=
for d in /sys/bus/pci/devices/*; do
    [ -e "$d/vendor" ] || continue
    say "pci $(basename "$d") vendor=$(cat "$d/vendor") device=$(cat "$d/device") class=$(cat "$d/class")"
    if [ "$(cat "$d/vendor")" = 0x1e93 ] && [ "$(cat "$d/device")" = 0x100b ]; then
        DEV=$d
    fi
done
[ -n "$DEV" ] || finish "FAIL vivian-ep (1e93:100b) not found"
say "vivian-ep at $(basename "$DEV")"

# BARs: one "start end flags" line per resource in /sys/.../resource
n=0
BAR0_START=
while read -r start end flags; do
    if [ "$n" -le 5 ] && [ $((end)) -ne 0 ]; then
        say "bar$n start=$start end=$end flags=$flags size=$((end - start + 1))"
        [ "$n" -eq 0 ] && BAR0_START=$start
    fi
    n=$((n + 1))
done < "$DEV/resource"

# Capability list straight from config space. The first 256 bytes are read once (one
# read() = 64 dword accesses on the device); hexdump on the file itself would pull the
# whole 4 KiB extended config space for every field.
CFG=$(dd if="$DEV/config" bs=256 count=1 2>/dev/null | hexdump -v -e '1/1 "%02x"')
cfg8() { echo "${CFG:$(($1 * 2)):2}"; }
cfg16() { echo "$(cfg8 $(($1 + 1)))$(cfg8 "$1")"; }
command_now() { dd if="$DEV/config" bs=2 skip=2 count=1 2>/dev/null | hexdump -v -e '1/2 "%04x"'; }

say "config status=0x$(cfg16 6) command=0x$(cfg16 4) intpin=0x$(cfg8 0x3d)"
ptr=$((0x$(cfg8 0x34)))
while [ "$ptr" -ne 0 ]; do
    id=$(cfg8 "$ptr")
    at=$(printf '0x%02x' "$ptr")
    case "$id" in
    01) say "cap $at id=0x01 PM pmc=0x$(cfg16 $((ptr + 2))) pmcsr=0x$(cfg16 $((ptr + 4)))" ;;
    05) mc=$((0x$(cfg16 $((ptr + 2)))))
        say "cap $at id=0x05 MSI msgctl=$(printf '0x%04x' "$mc") vectors=$((1 << ((mc >> 1) & 7))) 64bit=$(((mc >> 7) & 1)) pvm=$(((mc >> 8) & 1)) enabled=$((mc & 1))" ;;
    10) fl=$((0x$(cfg16 $((ptr + 2)))))
        say "cap $at id=0x10 PCIe flags=$(printf '0x%04x' "$fl") version=$((fl & 15)) porttype=$(((fl >> 4) & 15))" ;;
    *)  say "cap $at id=0x$id" ;;
    esac
    ptr=$((0x$(cfg8 $((ptr + 1)))))
done

# Without a bound driver memory decoding is off; the sysfs "enable" file turns it on.
echo 1 > "$DEV/enable"
say "enabled: command=0x$(command_now)"

poke() { # resourceN offset width [value]
    out=$(barpoke "$DEV/$1" "$2" "$3" $4 2>&1)
    rc=$?
    say "barpoke $1 off=$2 width=$3 ${4:+write=$4 }${out:+read=$out }rc=$rc"
}
poke resource0 0x0 32
poke resource0 0x700 16
poke resource0 0x8020 32
poke resource0 0x8024 32 0xa55
poke resource0 0xfffc 32
poke resource2 0x1020 32 0x1
poke resource2 0x3fff 8
poke resource4 0x0 32
poke resource4 0x6500170 8 0x7
poke resource4 0x7c00040 64 0x1122334455667788
poke resource4 0x7fffff8 64

# /dev/mem path (only on kernels with CONFIG_DEVMEM; the stock GKI kernel has none)
if [ -n "$BAR0_START" ] && out=$(devmem $((BAR0_START + 0x8030)) 32 2>&1); then
    say "devmem bar0+0x8030 read=$out"
    devmem $((BAR0_START + 0x8034)) 32 0xc0ffee00 && say "devmem bar0+0x8034 write=0xc0ffee00"
else
    say "devmem unavailable (${out:-no BAR0})"
fi

# MSI vectors the kernel allocated to other PCI devices (e.g. the PCIe ports of the switch
# topology): shows that the platform MSI domain is functional for devices next to ours.
grep -i msi /proc/interrupts | while read -r line; do say "irq $line"; done

finish "done"
