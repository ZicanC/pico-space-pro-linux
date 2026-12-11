#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
#
# Payload of drivers/psl_vivian_virtio/test/run-load.sh: the real stage B
# modules (rpmsg_ns, psl_virtio_rpmsg_bus or on the stock kernel the signed
# virtio_rpmsg_bus, psl_vivian_pci, psl_vivian_mbox, psl_liteipc,
# psl_vivian_virtio) are loaded by /init; this checks the
# registrations, reports what psl_vivian_virtio did with the endpoint (if
# any), unloads everything in reverse order and scans the kernel log.
# Last line: "LOADTEST-RESULT: PASS|FAIL".
pass=0
fail=0
ok() { pass=$((pass + 1)); echo "LOADTEST: PASS $*"; }
ko() { fail=$((fail + 1)); echo "LOADTEST: FAIL $*"; }
expect() { if eval "$2"; then ok "$1"; else ko "$1 [$2]"; fi; }

BUS=psl_virtio_rpmsg_bus
grep -q '^virtio_rpmsg_bus ' /proc/modules && BUS=virtio_rpmsg_bus	# stock signed module
echo "loadtest: kernel $(uname -r), rpmsg bus module $BUS"
lsmod | sed 's/^/loadtest: lsmod: /'
for m in rpmsg_ns $BUS psl_vivian_pci psl_vivian_mbox psl_liteipc psl_vivian_virtio; do
	expect "module $m loaded" 'grep -q "^$m " /proc/modules'
done
expect "aux driver psl_vivian_virtio registered" '[ -d /sys/bus/auxiliary/drivers/psl_vivian_virtio ]'
expect "virtio driver $BUS registered" '[ -d /sys/bus/virtio/drivers/$BUS ]'
# with vivian-ep: give the handshake + 0xa55 time (informational: depends on the
# state of B1/B2a and of the device model, not only on this module)
if [ -e /sys/bus/pci/devices/0000:00:02.0 ]; then
	grep -q " /sys/kernel/debug debugfs" /proc/mounts || mount -t debugfs debugfs /sys/kernel/debug
	t=0
	while [ $t -lt 30 ] && [ "$(ls /sys/bus/rpmsg/devices 2>/dev/null | wc -l)" -lt 2 ]; do sleep 1; t=$((t + 1)); done
	echo "loadtest: info: rpmsg devices after ${t}s: $(ls /sys/bus/rpmsg/devices 2>/dev/null | tr '\n' ' ')"
	cat /sys/kernel/debug/psl_vivian_virtio/*/stats 2>/dev/null | sed 's/^/loadtest: info: stats: /'
else
	sleep 3
fi
echo "loadtest: auxiliary devices: $(ls /sys/bus/auxiliary/devices 2>/dev/null | tr '\n' ' ')"
for d in /sys/bus/auxiliary/devices/*; do
	[ -e "$d" ] || continue
	drv=-; [ -L "$d/driver" ] && drv=$(basename "$(readlink "$d/driver")")
	echo "loadtest: aux $(basename "$d") driver=$drv"
done
echo "loadtest: virtio devices: $(ls /sys/bus/virtio/devices 2>/dev/null | tr '\n' ' ')"
dmesg | grep -E 'psl_vivian|psl_liteipc|psl_virtio' | sed 's/^/loadtest: log: /'
for m in psl_vivian_virtio psl_liteipc psl_vivian_mbox psl_vivian_pci $BUS rpmsg_ns; do
	if rmmod "$m"; then ok "rmmod $m"; else ko "rmmod $m"; fi
done
bad=$(dmesg | grep -E 'WARNING:|BUG:|Oops|KASAN|UBSAN|refcount_t|Unable to handle|possible circular' | head -20)
if [ -z "$bad" ]; then ok "kernel log clean"; else ko "kernel log:"; echo "$bad" | sed 's/^/loadtest: dmesg: /'; fi
echo "LOADTEST-RESULT: $([ $fail = 0 ] && echo PASS || echo FAIL) ($pass passed, $fail failed)"
