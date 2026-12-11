#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
# P3 fix payload "lr18dbg" (key: fix): endpoint create + open right after a PCI remove/rescan
# (abi-tests lr16 then lr18 failed on the debug kernel): repeat the sequence with error codes.
. /payload/lib.sh
start lr18dbg
wait_up 120 || true
abi-tests --wait 60 --no-traps --disruptive --only lr16,lr18 2>&1 | grep -E "^(ok|not ok)|FAIL" | sed 's/^/flt:   abi1: /'
for i in 1 2 3; do
	echo 1 > $D/remove; wait_gone 30; echo 1 > /sys/bus/pci/rescan
	w=0; while [ ! -e /sys/class/literpc/literpc_ctrl0 ] && [ $w -lt 600 ]; do usleep 100000; w=$((w + 1)); done
	say "cycle $i: ctrl0 in sysfs after ${w}x100ms, /dev/literpc_ctrl0 $( [ -c /dev/literpc_ctrl0 ] && echo present || echo ABSENT), literpc0 $( [ -c /dev/literpc0 ] && echo present || echo ABSENT)"
	ft sink fixdbg$i 2 2>&1 | sed "s/^/flt:   cycle $i immediate: /"
	usleep 2000000
	ft sink fixdbg$i 2 2>&1 | sed "s/^/flt:   cycle $i after 2 s: /"
done
dmesg | grep -iE "psl_literpc|literpc|rpmsg|virtio_rpmsg" | tail -n 40 | sed 's/^/flt:   dmesg: /'
reports
