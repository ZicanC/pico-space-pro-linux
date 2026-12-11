#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
#
# Payload of initramfs/test/run-tests.sh (mainline kernel): resident mdev -d (late misc
# device + removal), auxiliary bus binding, glibc programs from /payload/lib, ASLR state.
say() { echo "itest: $*"; }
mode=$(sed -n 's/.*psl\.mdev=\([a-z]*\).*/\1/p' /proc/cmdline); mode=${mode:-daemon}
say "randomize_va_space=$(cat /proc/sys/kernel/randomize_va_space) mdev=$mode PSL_LIB=${PSL_LIB:-unset} uptime=$(cut -d' ' -f1 /proc/uptime)"

# 1. a device node that appears ~3 s after insmod (module psl_late_misc, delay_ms=3000)
if psl-waitfor /dev/psl_late 15; then
	set -- $(ls -l /dev/psl_late)
	say "late-node: PRESENT node=${5%,}:$6 sysfs=$(cat /sys/class/misc/psl_late/dev) uptime=$(cut -d' ' -f1 /proc/uptime)"
else
	say "late-node: ABSENT (sysfs: $(cat /sys/class/misc/psl_late/dev 2>/dev/null || echo none))"
fi
# 2. rmmod: the daemon removes the node again
if rmmod psl_late_misc; then
	i=0
	while [ -e /dev/psl_late ] && [ "$i" -lt 300 ]; do usleep 10000; i=$((i + 1)); done
	if [ -e /dev/psl_late ]; then say "late-node-removal: STILL-PRESENT"; else say "late-node-removal: GONE"; fi
fi

# 3. auxiliary bus: psl_auxtest creates psl_auxtest.dev.0 below a platform parent and binds it
a=/sys/bus/auxiliary/devices/psl_auxtest.dev.0
drv=-; [ -L "$a/driver" ] && drv=$(basename "$(readlink "$a/driver")")
say "aux: device=$([ -e "$a" ] && echo present || echo absent) parent=$(basename "$(dirname "$(readlink -f "$a")")") driver=$drv probed=$(cat /sys/module/psl_auxtest/parameters/probed 2>/dev/null)"
rmmod psl_auxtest
say "aux: after rmmod: $(dmesg | grep -o 'psl_auxtest: unloaded.*' | tail -n1) device=$([ -e "$a" ] && echo present || echo absent)"

# 4. dynamic glibc program from /payload/lib, twice (layout identical only without ASLR)
o1=$(psl-dynrun /payload/bin/dynhello run1); r1=$?
o2=$(psl-dynrun /payload/bin/dynhello run2); r2=$?
echo "$o1"; echo "$o2"
say "dynrun: rc=$r1,$r2"
l1=$(echo "$o1" | sed -n 's/.*layout \(.*\) tag=.*/\1/p'); l2=$(echo "$o2" | sed -n 's/.*layout \(.*\) tag=.*/\1/p')
say "layout-equal: $([ -n "$l1" ] && [ "$l1" = "$l2" ] && echo yes || echo no)"
# direct exec through /lib/ld-linux-aarch64.so.1 -> /payload/lib/... (as a child of strace would)
LD_LIBRARY_PATH=/payload/lib /payload/bin/dynhello direct; say "direct-exec: rc=$?"
say "end"
