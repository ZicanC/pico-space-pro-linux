#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
#
# Payload of drivers/psl_vivian_virtio/test/run-load.sh: the real stage B
# modules (rpmsg_ns, psl_virtio_rpmsg_bus, psl_vivian_pci, psl_vivian_mbox,
# psl_liteipc, psl_vivian_virtio) are loaded by /init; this checks the
# registrations, reports what psl_vivian_virtio did with the endpoint (if
# any), unloads everything in reverse order and scans the kernel log.
# Last line: "LOADTEST-RESULT: PASS|FAIL".
pass=0
fail=0
ok() { pass=$((pass + 1)); echo "LOADTEST: PASS $*"; }
ko() { fail=$((fail + 1)); echo "LOADTEST: FAIL $*"; }
expect() { if eval "$2"; then ok "$1"; else ko "$1 [$2]"; fi; }

echo "loadtest: kernel $(uname -r)"
lsmod | sed 's/^/loadtest: lsmod: /'
for m in rpmsg_ns psl_virtio_rpmsg_bus psl_vivian_pci psl_vivian_mbox psl_liteipc psl_vivian_virtio; do
	expect "module $m loaded" 'grep -q "^$m " /proc/modules'
done
expect "aux driver psl_vivian_virtio registered" '[ -d /sys/bus/auxiliary/drivers/psl_vivian_virtio ]'
expect "virtio driver psl_virtio_rpmsg_bus registered" '[ -d /sys/bus/virtio/drivers/psl_virtio_rpmsg_bus ]'
sleep 3
echo "loadtest: auxiliary devices: $(ls /sys/bus/auxiliary/devices 2>/dev/null | tr '\n' ' ')"
for d in /sys/bus/auxiliary/devices/*; do
	[ -e "$d" ] || continue
	drv=-; [ -L "$d/driver" ] && drv=$(basename "$(readlink "$d/driver")")
	echo "loadtest: aux $(basename "$d") driver=$drv"
done
echo "loadtest: virtio devices: $(ls /sys/bus/virtio/devices 2>/dev/null | tr '\n' ' ')"
dmesg | grep -E 'psl_vivian|psl_liteipc|psl_virtio' | sed 's/^/loadtest: log: /'
for m in psl_vivian_virtio psl_liteipc psl_vivian_mbox psl_vivian_pci psl_virtio_rpmsg_bus rpmsg_ns; do
	if rmmod "$m"; then ok "rmmod $m"; else ko "rmmod $m"; fi
done
bad=$(dmesg | grep -E 'WARNING:|BUG:|Oops|KASAN|UBSAN|refcount_t|Unable to handle|possible circular' | head -20)
if [ -z "$bad" ]; then ok "kernel log clean"; else ko "kernel log:"; echo "$bad" | sed 's/^/loadtest: dmesg: /'; fi
echo "LOADTEST-RESULT: $([ $fail = 0 ] && echo PASS || echo FAIL) ($pass passed, $fail failed)"
