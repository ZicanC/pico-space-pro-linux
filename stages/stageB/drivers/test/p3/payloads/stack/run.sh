#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
#
# P3 configuration (b) / (c) full-stack life-cycle payload (/payload/run.sh, busybox sh).
# Composed by drivers/test/p3/run-b.sh / run-c.sh (name "stack"): the scenario payload's bin/
# lib/ ref/ plus abi-tests and copro-cli, with this file as run.sh. The rpmsg bus module is
# psl_virtio_rpmsg_bus on (b) and the signed stock virtio_rpmsg_bus on (c) (auto-detected).
#
#   1. full stack up (5 rpmsg devices, /dev/literpc_ctrl0, /dev/lq online, TestQueue), then
#      one driver-native-static scenario run (stdout == ref/vendor.out)
#   2. module unload / reload of the whole stack, p3b.cycles times (default 3)
#   3. one reload in a different (dependency-respecting) order: B1, literpc, testctl, mbox,
#      liteipc, litequeue, virtio, rpmsg_ns, VRB last (bus driver after the transport)
#   4. partial reloads: psl_literpc; psl_litequeue + testctl; the VRB; psl_vivian_virtio (waits
#      for the next link cycle's 0xa55); psl_vivian_mbox + dependants (new link cycle)
#   5. PCI driver unbind / bind, p3b.cycles times; once with /dev/lq and /dev/literpc_ctrl0
#      held open across the unbind (rmmod must fail while held; abi lr16 covers endpoints)
#   6. PCI remove / rescan, p3b.cycles times
#   7. abi-tests --disruptive --exhaustive under "ulimit -n 4096" after all cycles
#   8. kmemleak scan (debug kernel), DMA-API error count, lockdep debug_locks, kernel log scan
# After every reload / rebind the functional check "fcheck" runs: rpmsg device set, LiteRPC
# control device + name service, V name-service lookup (copro-cli), a tracking command round
# trip, LiteQueue COPRO queue (lq-info TestQueue) and the AP instance (debugfs info).
# Output: "p3b: PASS|FAIL <check>", last line "p3b: RESULT pass=N fail=M".
BDF=$(sed -n 's/.*bringup\.bdf=\([^ ]*\).*/\1/p' /proc/cmdline); BDF=${BDF:-0000:00:02.0}
CYCLES=$(sed -n 's/.*p3b\.cycles=\([0-9]*\).*/\1/p' /proc/cmdline); CYCLES=${CYCLES:-3}
D=/sys/bus/pci/devices/$BDF
KML=/sys/kernel/debug/kmemleak
CLI=/payload/bin/copro-cli
export PATH=/payload/bin:/bin
NP=0 NF=0
say() { echo "p3b: $*"; }
pass() { NP=$((NP + 1)); say "PASS $*"; }
fail() { NF=$((NF + 1)); say "FAIL $*"; }
check() { if eval "$2"; then pass "$1"; else fail "$1 [$2]"; fi; }
drv_of() { [ -L "$1/driver" ] && basename "$(readlink "$1/driver")" || echo -; }
modfile() { sed -n "s/^\([0-9]*-$1\.ko\)	.*/\1/p" /modules/modules.list | head -n1; }
load() { # module [params]
	local f m=$1; shift
	f=$(modfile "$m")
	[ -n "$f" ] || { say "no /modules file for $m"; return 1; }
	kmodload "/modules/$f" "$@" > /tmp/kml.out 2>&1 || { say "kmodload $m: $(cat /tmp/kml.out)"; return 1; }
	return 0
}
unload() { local m r=0; for m in "$@"; do rmmod "$m" 2>/tmp/rmmod.err || { say "rmmod $m: $(cat /tmp/rmmod.err)"; r=1; }; done; return $r; }
VRB=psl_virtio_rpmsg_bus
[ -d /sys/module/virtio_rpmsg_bus ] && [ ! -d /sys/module/psl_virtio_rpmsg_bus ] && VRB=virtio_rpmsg_bus
ORDER="rpmsg_ns $VRB psl_vivian_pci psl_vivian_mbox psl_liteipc psl_vivian_virtio psl_literpc psl_litequeue psl_vivian_testctl"
REV="psl_vivian_testctl psl_litequeue psl_literpc psl_vivian_virtio psl_liteipc psl_vivian_mbox psl_vivian_pci $VRB rpmsg_ns"
nrpmsg() { ls /sys/bus/rpmsg/devices 2>/dev/null | wc -l; }
lqstate() { cat /sys/kernel/debug/psl_litequeue/state 2>/dev/null; }

# stack_up: everything a userspace client needs is there
stack_up() {
	[ "$(nrpmsg)" = 5 ] || return 1
	[ -c /dev/literpc_ctrl0 ] && [ -c /dev/literpc0 ] || return 1
	[ "$(cat /sys/class/literpc/literpc_ctrl0/device/name 2>/dev/null)" = rpmsg_chrdev:A55 ] || return 1
	[ -c /dev/lq ] && [ "$(lqstate)" = online ] || return 1
	grep -q '^ap_cnt=[1-9]' /sys/kernel/debug/psl_litequeue/info 2>/dev/null || return 1
	return 0
}
wait_up() { # timeout_s
	local w=0
	while [ "$w" -lt $(($1 * 10)) ]; do stack_up && return 0; usleep 100000; w=$((w + 1)); done
	return 1
}
stack_gone() {
	[ "$(nrpmsg)" = 0 ] && [ ! -e /dev/literpc_ctrl0 ] && [ ! -e /dev/lq ] && [ -z "$(ls /sys/class/literpc 2>/dev/null)" ]
}
wait_gone() { local w=0; while [ "$w" -lt 100 ]; do stack_gone && return 0; usleep 100000; w=$((w + 1)); done; return 1; }
showstate() {
	say "  endpoint driver=$(drv_of "$D") rpmsg=$(ls /sys/bus/rpmsg/devices 2>/dev/null | tr '\n' ' ')"
	say "  literpc=$(ls /sys/class/literpc 2>/dev/null | tr '\n' ' ') dev=$(ls /dev | grep -E '^(literpc|lq$)' | tr '\n' ' ') lq=$(lqstate)"
	[ -e /sys/kernel/debug/psl_litequeue/info ] && sed 's/^/p3b:   lqinfo: /' /sys/kernel/debug/psl_litequeue/info
}
fcheck() { # tag
	local t=$1 o r
	if wait_up 60; then pass "$t: stack up (5 rpmsg devices, literpc_ctrl0/literpc0, /dev/lq online with AP instance)"
	else fail "$t: stack up"; showstate; return; fi
	check "$t: literpc0 is svr-FIXED_ADDR_0" '[ "$(cat /sys/class/literpc/literpc_ctrl0/literpc0/ept_name)" = svr-FIXED_ADDR_0 ]'
	o=$(timeout 30 $CLI lookup brpc_tracking_svr 2>&1); r=$?
	check "$t: copro-cli lookup brpc_tracking_svr ($o)" '[ $r = 0 ] && echo "$o" | grep -q "addr 0x"'
	o=$(timeout 30 $CLI track-cmd 0x0b 0 0 2>&1); r=$?
	check "$t: copro-cli track-cmd 0x0b ($o)" '[ $r = 0 ] && echo "$o" | grep -q "op_res=0"'
	o=$(timeout 30 $CLI lq-info TestQueue 2>&1); r=$?
	check "$t: copro-cli lq-info TestQueue ($o)" '[ $r = 0 ] && echo "$o" | grep -q "e_sz=64 e_cnt=8"'
}

say "start bdf=$BDF cycles=$CYCLES kernel=$(uname -r) vrb=$VRB"
[ -e "$KML" ] && echo clear > "$KML"
# ---------------------------------------------------------------- 1. stack + scenario
fcheck initial
showstate
PSL_DN_WAIT_S=30 timeout 600 /payload/bin/driver-native-static > /tmp/dn.out 2> /tmp/dn.err; r=$?
check "scenario driver-native-static rc=0 (rc=$r)" '[ $r = 0 ]'
# P3 fix V11: driver-native prints step15r lines after the legacy output (data path after
# LiteQueue offline -> online); everything else is still the legacy vendor.out
check "scenario stdout without step15r == ref/vendor.out" 'grep -v "^step15r" /tmp/dn.out | cmp -s - /payload/ref/vendor.out'
check "scenario step15r: 2 elements read from TestQueue and from the AP queue after online" '[ "$(grep -c "^step15r .*read=2 " /tmp/dn.out)" = 2 ]'
grep -E 'FAIL|TIMEOUT|failure' /tmp/dn.err | sed 's/^/p3b:   dn: /'

# ---------------------------------------------------------------- 2. full reload cycles
i=1
while [ "$i" -le "$CYCLES" ]; do
	unload $REV; r=$?
	check "reload $i: rmmod of all 9 modules" '[ $r = 0 ]'
	check "reload $i: stack gone (no rpmsg devices, literpc class empty, no /dev/lq), endpoint unbound" 'wait_gone && [ "$(drv_of "$D")" = - ]'
	r=0; for m in $ORDER; do load "$m" || r=1; done
	check "reload $i: kmodload of all 9 modules" '[ $r = 0 ]'
	fcheck "reload $i"
	i=$((i + 1))
done
# ---------------------------------------------------------------- 3. other load order
unload $REV
r=0
for m in psl_vivian_pci psl_literpc psl_vivian_testctl psl_vivian_mbox psl_liteipc psl_litequeue psl_vivian_virtio; do
	load "$m" || r=1
done
usleep 2000000
check "order: no rpmsg devices before the bus driver is loaded" '[ "$(nrpmsg)" = 0 ]'
load rpmsg_ns || r=1
load $VRB || r=1
check "order: B1, literpc, testctl, mbox, liteipc, litequeue, virtio, rpmsg_ns, VRB loaded" '[ $r = 0 ]'
fcheck "order"
# ---------------------------------------------------------------- 4. partial reloads
unload psl_literpc; r=$?
check "partial literpc: rmmod, literpc class gone" '[ $r = 0 ] && [ -z "$(ls /sys/class/literpc 2>/dev/null)" ] && [ ! -e /dev/literpc_ctrl0 ]'
load psl_literpc
fcheck "partial literpc"
unload psl_vivian_testctl psl_litequeue; r=$?
check "partial litequeue: rmmod, /dev/lq gone" '[ $r = 0 ] && [ ! -e /dev/lq ]'
load psl_litequeue; load psl_vivian_testctl
fcheck "partial litequeue"
unload $VRB; r=$?
check "partial VRB: rmmod, rpmsg devices and literpc devices gone" '[ $r = 0 ] && [ "$(nrpmsg)" = 0 ] && [ ! -e /dev/literpc_ctrl0 ]'
load $VRB
fcheck "partial VRB"
# psl_vivian_virtio alone: the resource table is published and 0xa55 sent once per link cycle
# (device-spec 8.4, 8.5 rule 6); the stock copro_virtio also only re-reads the table on a new
# 0xa55. So after a B3-only reload the transport waits for 0xa55 until the next link cycle,
# which the psl_vivian_mbox reload below provides (BME off/on -> new handshake -> 0xa55).
unload psl_vivian_virtio; r=$?
check "partial virtio: rmmod, rpmsg devices gone" '[ $r = 0 ] && [ "$(nrpmsg)" = 0 ]'
load psl_vivian_virtio
usleep 3000000
check "partial virtio: rebound B3 waits for 0xa55 (no rpmsg devices in the same link cycle)" '[ "$(nrpmsg)" = 0 ] && grep -qs "state: wait-a55" /sys/kernel/debug/psl_vivian_virtio/*/stats'
unload psl_vivian_testctl psl_litequeue psl_vivian_virtio psl_liteipc psl_vivian_mbox; r=$?
check "partial mbox: rmmod mbox + dependants" '[ $r = 0 ]'
for m in psl_vivian_mbox psl_liteipc psl_vivian_virtio psl_litequeue psl_vivian_testctl; do load "$m"; done
fcheck "partial mbox"
# ---------------------------------------------------------------- 5. PCI unbind / bind
i=1
while [ "$i" -le "$CYCLES" ]; do
	echo "$BDF" > /sys/bus/pci/drivers/psl_vivian_pci/unbind
	check "unbind $i: endpoint unbound, stack gone" '[ "$(drv_of "$D")" = - ] && wait_gone'
	echo "$BDF" > /sys/bus/pci/drivers/psl_vivian_pci/bind
	fcheck "bind $i"
	i=$((i + 1))
done
# held handles across an unbind
exec 3<> /dev/lq
exec 4<> /dev/literpc_ctrl0
echo "$BDF" > /sys/bus/pci/drivers/psl_vivian_pci/unbind
check "held: unbind with /dev/lq and /dev/literpc_ctrl0 open, stack gone" '[ "$(drv_of "$D")" = - ] && wait_gone'
rmmod psl_litequeue 2>/dev/null; r1=$?
rmmod psl_literpc 2>/dev/null; r2=$?
check "held: rmmod psl_litequeue / psl_literpc refused while files are open" '[ $r1 != 0 ] && [ $r2 != 0 ]'
echo "$BDF" > /sys/bus/pci/drivers/psl_vivian_pci/bind
fcheck "held rebind"
exec 3>&- 4>&-
# ---------------------------------------------------------------- 6. PCI remove / rescan
i=1
while [ "$i" -le "$CYCLES" ]; do
	echo 1 > "$D/remove"
	check "remove $i: endpoint gone, stack gone" '[ ! -e "$D" ] && wait_gone'
	echo 1 > /sys/bus/pci/rescan
	fcheck "rescan $i"
	i=$((i + 1))
done
# ---------------------------------------------------------------- 7. ABI tests after the cycles
( ulimit -n 4096; timeout 1500 /payload/bin/abi-tests --wait 30 --disruptive --exhaustive ) > /tmp/abi.tap 2> /tmp/abi.err; r=$?
sed 's/^/p3b:   abi: /' /tmp/abi.tap | grep -v '^p3b:   abi: ok '
check "abi-tests --disruptive --exhaustive (ulimit -n 4096) after the cycles: rc=0, 0 not ok ($(grep -c '^ok ' /tmp/abi.tap) ok)" '[ $r = 0 ] && ! grep -q "^not ok" /tmp/abi.tap'
fcheck final
# ---------------------------------------------------------------- 8. debug reports
if [ -e "$KML" ]; then
	echo scan > "$KML"; sleep 6; echo scan > "$KML"
	n=$(grep -c 'unreferenced object' "$KML")
	check "kmemleak: 0 unreferenced objects ($n)" '[ "$n" = 0 ]'
	[ "$n" = 0 ] || head -n 120 "$KML" | sed 's/^/p3b:   kmemleak: /'
fi
if [ -e /sys/kernel/debug/dma-api/error_count ]; then
	n=$(cat /sys/kernel/debug/dma-api/error_count)
	check "DMA-API error_count 0 ($n)" '[ "$n" = 0 ]'
fi
if [ -e /proc/lockdep_stats ]; then
	n=$(sed -n 's/^ *debug_locks: *//p' /proc/lockdep_stats)
	check "lockdep debug_locks still 1 ($n)" '[ "$n" = 1 ]'
fi
KW='WARNING:|BUG:|KASAN|UBSAN|kmemleak: [0-9]+ new suspected|possible circular|inconsistent lock|possible recursive|DMA-API: .*(leak|wrong|failed|not mapped|free)|Oops|refcount_t|list_(add|del) corruption|ODEBUG'
dmesg > /tmp/dmesg.txt
n=$(grep -cE "$KW" /tmp/dmesg.txt)
check "kernel log: 0 problem lines ($n)" '[ "$n" = 0 ]'
grep -E "$KW" /tmp/dmesg.txt | head -n 40 | sed 's/^/p3b:   dmesg: /'
say "RESULT pass=$NP fail=$NF"
[ "$NF" = 0 ]
