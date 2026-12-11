#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
#
# Payload of drivers/test/b8/run-tsync.sh: runs /payload/bin/tsync-abi against the time sync
# ABI of the booted configuration. /payload/params (written by the runner) sets
#   T0 PERIOD CNTP   pulse schedule (ms, ms) and counter period (ns) of the model scenario
#   VCLOCK           raw | peer (tsync-abi --vclock)
#   OWN              1 = psl_time_sync is loaded: also run the phases only our driver gets
#                    (malformed input, parallel writes, driver unbind/bind, endpoint unbind/bind)
#   K_OWN K_AUX K_PCI  first pulse of each of those phases
# The TAP output of a phase is collected in a file and printed at the end between
# "b8-tsync: BEGIN <phase>" and "b8-tsync: END <phase>" with the console log level lowered,
# so that kernel messages cannot land inside it.
. /payload/params
T=/payload/bin/tsync-abi
ARGS="--t0 $T0 --period $PERIOD --cnt-period $CNTP --vclock $VCLOCK"
BDF=$(sed -n 's/.*[ ^]bringup.bdf=\([^ ]*\).*/\1/p' /proc/cmdline); BDF=${BDF:-0000:00:02.0}
say() { echo "b8-tsync: $*"; }
up() { cut -d' ' -f1 /proc/uptime; }
tsdevs() { (cd /sys/bus/auxiliary/drivers/psl_time_sync 2>/dev/null && ls -d psl_vivian.tsync.* 2>/dev/null | tr '\n' ' '); }
emit() {	# phase file...
	ph=$1; shift
	dmesg -n 1
	echo "b8-tsync: BEGIN $ph"
	cat "$@"
	echo "b8-tsync: END $ph"
	dmesg -n 8
}

say "start uptime=$(up) params: $(tr '\n' ' ' < /payload/params)"
dmesg | grep -E 'arch_timer: .*running at' | sed 's/^/b8-tsync: /'
ls -l /dev/copro_ts 2>&1 | sed 's/^/b8-tsync: /'
say "drivers: $(ls -d /sys/bus/platform/drivers/*time_sync*/*time_sync* 2>/dev/null | tr '\n' ' ')$(tsdevs)"

$T --phase common $ARGS > /tmp/common.tap 2>&1
say "common rc=$? uptime=$(up)"

if [ "$OWN" = 1 ]; then
	D=/sys/bus/auxiliary/drivers/psl_time_sync
	$T --phase own --first "$K_OWN" $ARGS > /tmp/own-1.tap 2>&1
	say "own rc=$? uptime=$(up)"

	# the lite_ipc side alone: unbind and bind our auxiliary driver
	A=$(tsdevs | cut -d' ' -f1)
	say "auxiliary device: ${A:-none}"
	echo "$A" > $D/unbind; say "unbind $A rc=$? left: $(tsdevs)"
	echo "$A" > $D/bind; say "bind $A rc=$? now: $(tsdevs)"
	$T --phase rebind --first "$K_AUX" $ARGS > /tmp/own-2.tap 2>&1
	say "rebind (auxiliary) rc=$? uptime=$(up)"

	# a new link cycle: unbind and bind the endpoint; our device goes and comes back
	P=/sys/bus/pci/drivers/psl_vivian_pci
	echo "$BDF" > $P/unbind; say "unbind $BDF rc=$? left: $(tsdevs)"
	echo "$BDF" > $P/bind; say "bind $BDF rc=$?"
	i=0
	while [ $i -lt 100 ] && [ -z "$(tsdevs)" ]; do sleep 0.05; i=$((i + 1)); done
	say "tsync devices after $i polls: $(tsdevs) uptime=$(up)"
	$T --phase rebind --first "$K_PCI" $ARGS > /tmp/own-3.tap 2>&1
	say "rebind (endpoint) rc=$? uptime=$(up)"
fi

grep -E 'MSI.* 16 |ITS-PCI-MSI.*-16 ' /proc/interrupts | sed 's/^/b8-tsync: irq: /'
K=/sys/kernel/debug/kmemleak
if [ -e $K ]; then	# debug kernel: two scans, then the report (empty = no leak)
	echo scan > $K; sleep 6; echo scan > $K
	say "kmemleak report: $(wc -l < $K) lines"
	head -n 60 $K
fi
emit common /tmp/common.tap
[ "$OWN" != 1 ] || emit own /tmp/own-1.tap /tmp/own-2.tap /tmp/own-3.tap
say "done uptime=$(up)"
