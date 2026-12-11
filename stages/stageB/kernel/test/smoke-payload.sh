#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
# Guest half of kernel/test/smoke.sh. Installed as /payload/run.sh in the stage B test initramfs
# (initramfs/build-initramfs.sh); /init runs it after loading /modules/modules.list
# (rpmsg_ns.ko, virtio_rpmsg_bus.ko of the kernel under test).
#
# Payload files: hello_stageb.ko (built by kernel/build-ext-module.sh), hello_test (static).
# Kernel command line options read here:
#   psl.selftest=a,b,...   after the normal checks, load hello_stageb with selftest=<name> for
#                          each name (deliberate bugs, see hello_selftests[] in hello_stageb.c)
#   psl.rounds=N           load/exercise/unload rounds of hello_stageb (default 2)
# Every line written here starts with "smoke: "; the host side greps for them.
P=/payload
nfail=0
ok()  { echo "smoke: OK   $*"; }
bad() { echo "smoke: FAIL $*"; nfail=$((nfail + 1)); }
# expect DESCRIPTION COMMAND...: run the command, OK if it exits 0
expect() { _d=$1; shift; if "$@"; then ok "$_d"; else bad "$_d"; fi; }
getarg() {
	_v=$2
	for _a in $(cat /proc/cmdline); do
		case "$_a" in "$1"=*) _v=${_a#*=} ;; esac
	done
	echo "$_v"
}
up() { cut -d' ' -f1 /proc/uptime; }
kmsg() { echo "smoke: $*" > /dev/kmsg 2>/dev/null; }

echo "smoke: start kernel=$(uname -r) uptime=$(up)"
echo "smoke: cpu $(grep -m1 '^Features' /proc/cpuinfo)"
# ShadowCallStack is 0 kB when the kernel runs with PAC instead of SCS (dynamic SCS).
echo "smoke: meminfo $(grep ShadowCallStack /proc/meminfo | tr -s ' ')"
zcat /proc/config.gz 2>/dev/null |
	grep -E '^CONFIG_(LOCALVERSION|CFI_CLANG|SHADOW_CALL_STACK|KASAN_GENERIC|PROVE_LOCKING|DEBUG_KMEMLEAK|MODVERSIONS|PANIC_ON_OOPS)=' |
	sed 's/^/smoke: config /'

# --- 1. the rpmsg modules of the kernel build (loaded by /init) ------------------------------
for m in rpmsg_ns virtio_rpmsg_bus; do
	expect "module $m is live" grep -q "^$m .* Live " /proc/modules
done
expect "virtio driver virtio_rpmsg_bus registered" test -d /sys/bus/virtio/drivers/virtio_rpmsg_bus
expect "rpmsg driver rpmsg_ns registered" test -d /sys/bus/rpmsg/drivers/rpmsg_ns
expect "rpmsg_ns is used by virtio_rpmsg_bus" grep -q '^rpmsg_ns .* virtio_rpmsg_bus' /proc/modules

# --- 2. hello_stageb: load, exercise from user space, unload --------------------------------
rounds=$(getarg psl.rounds 2)
i=1
while [ "$i" -le "$rounds" ]; do
	t0=$(up)
	kmsg "round $i: insmod hello_stageb"
	r=$(kmodload "$P/hello_stageb.ko")
	expect "round $i: insmod hello_stageb.ko ($r)" [ "$r" = OK ]
	expect "round $i: platform device bound to hello-stageb" \
		test -e /sys/bus/platform/drivers/hello-stageb/hello-stageb
	# no devtmpfs: create the node from the dynamic minor
	if IFS=: read -r maj min < /sys/class/misc/hello_stageb/dev 2>/dev/null; then
		rm -f /dev/hello_stageb
		mknod /dev/hello_stageb c "$maj" "$min"
		ok "round $i: misc device hello_stageb is $maj:$min"
	else
		bad "round $i: /sys/class/misc/hello_stageb/dev missing"
	fi
	"$P/hello_test" /dev/hello_stageb
	expect "round $i: hello_test exit status 0" [ $? -eq 0 ]
	echo "smoke: round $i: debugfs stats: $(cat /sys/kernel/debug/hello_stageb/stats 2>&1)"
	kmsg "round $i: rmmod hello_stageb"
	expect "round $i: rmmod hello_stageb" rmmod hello_stageb
	expect "round $i: /sys/module/hello_stageb gone" test ! -e /sys/module/hello_stageb
	expect "round $i: misc device gone" test ! -e /sys/class/misc/hello_stageb
	expect "round $i: platform driver gone" test ! -e /sys/bus/platform/drivers/hello-stageb
	echo "smoke: round $i: uptime $t0 -> $(up)"
	i=$((i + 1))
done

# --- 3. unload the rpmsg modules (dependency order) ------------------------------------------
expect "rmmod virtio_rpmsg_bus" rmmod virtio_rpmsg_bus
expect "rmmod rpmsg_ns" rmmod rpmsg_ns
expect "no module left loaded" test ! -s /proc/modules

# --- 4. optional deliberate bugs -------------------------------------------------------------
for s in $(getarg psl.selftest "" | tr ',' ' '); do
	echo "smoke: selftest $s: start uptime=$(up)"
	kmsg "selftest $s: insmod"
	r=$(kmodload "$P/hello_stageb.ko" "selftest=$s")
	echo "smoke: selftest $s: insmod $r"
	if [ "$s" = leak ] && [ -e /sys/kernel/debug/kmemleak ]; then
		sleep 6       # kmemleak ignores objects younger than 5 s
		echo scan > /sys/kernel/debug/kmemleak
		echo "smoke: selftest $s: kmemleak report:"
		sed 's/^/smoke:   /' /sys/kernel/debug/kmemleak | head -n 40
	fi
	rmmod hello_stageb 2>&1 | sed 's/^/smoke:   /'
	echo "smoke: selftest $s: rmmod done, /sys/module/hello_stageb $([ -e /sys/module/hello_stageb ] && echo present || echo gone)"
done

echo "smoke: tainted=$(cat /proc/sys/kernel/tainted)"
echo "smoke: end uptime=$(up)"
if [ "$nfail" -eq 0 ]; then echo "smoke: RESULT PASS"; else echo "smoke: RESULT FAIL ($nfail failed checks)"; fi
exit "$nfail"
