#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
# Guest payload of drivers/psl_literpc/test/run-tests.sh (busybox sh).
# Modules loaded by /init before this runs: psl_vivian_pci (symbol provider),
# psl_literpc, psl_lrpc_fakebus (TEST ONLY loopback rpmsg channel).
# 1. /payload/lrpc_test (static, TAP)  2. unload, reload in the other order,
# unload with the channel present  3. kernel log / kmemleak check.
fail=0
say() { echo "lrpc-payload: $*"; }
kmemleak_check() {	# $1 = label; leaks of our modules show psl_l* frames while loaded
	[ -w /sys/kernel/debug/kmemleak ] || return 0
	sleep 6	# kmemleak ignores objects younger than 5 s
	echo scan > /sys/kernel/debug/kmemleak
	sleep 2
	echo scan > /sys/kernel/debug/kmemleak
	cat /sys/kernel/debug/kmemleak > /tmp/kmemleak.txt
	total=$(grep -c '^unreferenced object' /tmp/kmemleak.txt)
	ours=$(grep -c 'psl_l' /tmp/kmemleak.txt)
	say "kmemleak ($1): $total new suspected leaks, $ours stack lines mention psl_l*"
	[ "$ours" = 0 ] || { grep -B2 -A20 'psl_l' /tmp/kmemleak.txt | head -120; fail=1; }
}

grep -q ' /sys/kernel/debug ' /proc/mounts || mount -t debugfs debugfs /sys/kernel/debug
klog0=$(dmesg | wc -l)	# only kernel messages from here on are judged
[ -w /sys/kernel/debug/kmemleak ] && echo clear > /sys/kernel/debug/kmemleak	# forget boot-time reports
say "kernel $(uname -r)"
lsmod

/payload/lrpc_test
rc=$?
say "lrpc_test exit=$rc"
[ "$rc" = 0 ] || fail=1
kmemleak_check "after lrpc_test, modules loaded"

# unload: the channel goes first (driver remove), then the driver
if rmmod psl_lrpc_fakebus; then say "rmmod psl_lrpc_fakebus ok"; else say "rmmod psl_lrpc_fakebus FAILED"; fail=1; fi
n=$(ls /sys/class/literpc 2>/dev/null | wc -l)
say "class entries after channel removal: $n"
[ "$n" = 0 ] || fail=1
if rmmod psl_literpc; then say "rmmod psl_literpc ok"; else say "rmmod psl_literpc FAILED"; fail=1; fi
[ -e /sys/class/literpc ] && { say "class literpc still registered"; fail=1; }

# reload in the other order: channel first, driver later (late probe)
insmod /modules/*-psl_lrpc_fakebus.ko || { say "insmod fakebus FAILED"; fail=1; }
insmod /modules/*-psl_literpc.ko || { say "insmod psl_literpc FAILED"; fail=1; }
if psl-waitfor -q /sys/class/literpc/literpc_ctrl0 5 &&
   [ "$(cat /sys/class/literpc/literpc0/ept_name)" = svr-FIXED_ADDR_0 ] &&
   [ "$(cat /sys/class/literpc/literpc_ctrl0/device/name)" = rpmsg_chrdev:A55 ]; then
	say "late probe ok: $(ls /sys/class/literpc | tr '\n' ' ')"
else
	say "late probe FAILED"; fail=1
fi
# driver unload while the channel exists (unbind through module removal)
if rmmod psl_literpc; then say "rmmod psl_literpc (channel present) ok"; else say "rmmod psl_literpc (channel present) FAILED"; fail=1; fi
[ -e /sys/class/literpc ] && { say "class literpc left behind"; fail=1; }
rmmod psl_lrpc_fakebus || { say "final rmmod fakebus FAILED"; fail=1; }
kmemleak_check "after unload/reload/unload (frames of unloaded modules are not symbolised)"

bad=$(dmesg | tail -n +$((klog0 + 1)) | grep -E 'BUG:|WARNING:|Oops|KASAN|UBSAN|refcount_t|list_add corruption|list_del corruption|possible circular|possible recursive|inconsistent lock|kernel BUG|Call trace' | grep -v 'kmemleak')
if [ -n "$bad" ]; then
	say "kernel log has warnings:"
	echo "$bad" | head -40
	fail=1
else
	say "kernel log: no BUG/WARNING/KASAN/UBSAN/lockdep reports since the payload started"
fi
dmesg | grep -E 'psl_literpc|psl_lrpc' | tail -n 20

if [ "$fail" = 0 ]; then echo "LRPC-PAYLOAD: PASS"; else echo "LRPC-PAYLOAD: FAIL"; fi
