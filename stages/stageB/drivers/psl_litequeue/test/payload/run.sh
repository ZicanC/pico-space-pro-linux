#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
#
# Payload of drivers/psl_litequeue/test/run-test.sh: runs /payload/bin/lq_test
# with lqtest.mode / lqtest.attempts / lqtest.result from the kernel command line,
# then module unload/reload checks and a kernel-log digest.
arg() { sed -n "s/.*[ ^]$1=\([^ ]*\).*/\1/p" /proc/cmdline | tail -n1; }
up() { cut -d' ' -f1 /proc/uptime; }
MODE=$(arg lqtest.mode); MODE=${MODE:-basic}
A=$(arg lqtest.attempts); R=$(arg lqtest.result)
echo "lqtest: start uptime=$(up) mode=$MODE attempts=$A result=$R"
echo "lqtest: auxiliary: $(ls /sys/bus/auxiliary/devices 2>/dev/null | tr '\n' ' ')"
echo "lqtest: modules: $(cut -d' ' -f1 /proc/modules | tr '\n' ' ')"
grep -i cma /proc/meminfo | tr '\n' ' '; echo

/payload/bin/lq_test "$MODE" $A $R
echo "lqtest: lq_test rc=$? uptime=$(up)"
echo "lqtest: info: $(tr '\n' ' ' < /sys/kernel/debug/psl_litequeue/info)"
ls -l /sys/kernel/debug/copro_litequeue /sys/kernel/debug/psl_copro_testctl 2>&1 | sed 's/^/lqtest: dbg: /'

if [ "$MODE" = basic ]; then
	# unload while online, reload, go online again, unload again
	rmmod psl_vivian_testctl && rmmod psl_litequeue
	echo "lqtest: rmmod rc=$? lq=$([ -e /sys/class/misc/lq ] && echo present || echo gone) dbg=$([ -e /sys/kernel/debug/psl_litequeue ] && echo present || echo gone)"
	insmod /modules/*-psl_litequeue.ko test_hooks=1 && insmod /modules/*-psl_vivian_testctl.ko
	echo "lqtest: insmod rc=$?"
	psl-waitfor -q /dev/lq 30 && echo "lqtest: /dev/lq back after reload uptime=$(up) state=$(cat /sys/kernel/debug/psl_litequeue/state)"
	rmmod psl_vivian_testctl && rmmod psl_litequeue
	echo "lqtest: second rmmod rc=$?"
fi
if [ -e /sys/kernel/debug/kmemleak ]; then
	echo scan > /sys/kernel/debug/kmemleak; sleep 6; echo scan > /sys/kernel/debug/kmemleak
	echo "lqtest: kmemleak: $(grep -c 'unreferenced object' /sys/kernel/debug/kmemleak) unreferenced"
	head -40 /sys/kernel/debug/kmemleak
fi
PROB='(^|[^A-Za-z_])BUG[: ]|WARNING:|KASAN:|Oops|DMA-API: [^ ]+ [^ ]+: |circular locking|refcount_t:|suspected memory leak'
echo "lqtest: kernel-log problems: $(dmesg | grep -c -E "$PROB")"
dmesg | grep -E "$PROB" | head -20
dmesg | grep -E 'psl_|mock|LiteQueue|litequeue' | tail -60
echo "lqtest: done uptime=$(up)"
