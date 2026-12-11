#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
#
# B8 life-cycle payload of the sensor modules (SENSOR=1 run-b.sh / run-c.sh sensor-cycle;
# composed of out/userspace/payload/b8 + bin/sns-hold + this file):
#   1. sns-hold: a configured /dev/copro_sensor across PCI remove + rescan (offline: EINVAL,
#      online: session and configuration come back by themselves, same ring)
#   2. sensor-abi s01,s02 after the link cycle
#   3. modules in use cannot go: psl_literpc / psl_litequeue while the sensor modules are
#      loaded, psl_copro_sensor while psl_copro_als is loaded or a node is open
#   4. rmmod psl_copro_als + psl_copro_sensor (nodes and platform devices gone), reload,
#      sensor-abi s01,s02,s04 again; twice
#   5. kmemleak scan (debug kernel), kernel log scan
# Output: "sns-cycle: PASS|FAIL <check>", last line "sns-cycle: RESULT pass=N fail=M".
. /payload/common.sh
BDF=$(sed -n 's/.*bringup\.bdf=\([^ ]*\).*/\1/p' /proc/cmdline); BDF=${BDF:-0000:00:02.0}
KML=/sys/kernel/debug/kmemleak
NP=0 NF=0
say() { echo "sns-cycle: $*"; }
pass() { NP=$((NP + 1)); say "PASS $*"; }
fail() { NF=$((NF + 1)); say "FAIL $*"; }
check() { if eval "$2"; then pass "$1"; else fail "$1 [$2]"; fi; }
modfile() { sed -n "s/^\([0-9]*-$1\.ko\)	.*/\1/p" /modules/modules.list | head -n1; }
load() { kmodload "/modules/$(modfile "$1")" > /tmp/kml.out 2>&1 || { say "kmodload $1: $(cat /tmp/kml.out)"; return 1; }; }
nodes() { ls /dev | grep -c -E '^copro_(sensor|ctrl|tracker|als)$'; }
abi() { # ids
	timeout 300 /payload/bin/sensor-abi --wait "$UT_WAIT" --only "$1" > /tmp/abi.tap 2> /tmp/abi.err
	rc=$?
	[ "$rc" = 0 ] || sed 's/^/sns-cycle:   | /' /tmp/abi.tap
	return "$rc"
}

ut_env sensor-cycle
ut_wait_devices
psl-waitfor /dev/copro_sensor "$UT_WAIT" || true
psl-waitfor /dev/copro_als "$UT_WAIT" || true

say "1. link cycle with a configured node"
/payload/bin/sns-hold "$BDF" > /tmp/hold.out 2>&1; rc=$?
sed 's/^/sns-cycle:   /' /tmp/hold.out
check "sns-hold" "[ $rc = 0 ]"

say "2. sensor-abi after the link cycle"
check "sensor-abi s01,s02" "abi s01,s02"

say "3. modules in use"
check "rmmod psl_literpc refused" "! rmmod psl_literpc 2>/dev/null"
check "rmmod psl_litequeue refused" "! rmmod psl_litequeue 2>/dev/null"
check "rmmod psl_copro_sensor refused (psl_copro_als loaded)" "! rmmod psl_copro_sensor 2>/dev/null"
sleep 2 < /dev/copro_ctrl &
usleep 300000
check "rmmod psl_copro_als works with another node open" "rmmod psl_copro_als"
check "rmmod psl_copro_sensor refused (node open)" "! rmmod psl_copro_sensor 2>/dev/null"
wait
check "load psl_copro_als again" "load psl_copro_als"

for i in 1 2; do
	say "4.$i unload / reload"
	check "rmmod psl_copro_als psl_copro_sensor" "rmmod psl_copro_als && rmmod psl_copro_sensor"
	usleep 300000
	check "nodes gone" "[ \$(nodes) = 0 ]"
	check "platform devices gone" "[ ! -e /sys/bus/platform/devices/psl_copro_sensor ] && [ ! -e /sys/bus/platform/devices/psl_copro_als ]"
	check "reload" "load psl_copro_sensor && load psl_copro_als"
	psl-waitfor /dev/copro_als 10 > /dev/null 2>&1 || true
	check "4 nodes" "[ \$(nodes) = 4 ]"
	check "sensor-abi s01,s02,s04" "abi s01,s02,s04"
done

say "5. kernel checks"
if [ -e "$KML" ]; then
	echo scan > "$KML"; sleep 6; echo scan > "$KML"
	n=$(grep -c '^unreferenced object' "$KML")
	[ "$n" = 0 ] || head -n 40 "$KML" | sed 's/^/sns-cycle:   kmemleak: /'
	check "kmemleak: no unreferenced object" "[ $n = 0 ]"
fi
p=$(dmesg | grep -cE 'BUG:|WARNING:|Oops|Call trace|KASAN|UBSAN|possible circular|inconsistent lock|refcount_t|list_(add|del) corruption')
[ "$p" = 0 ] || dmesg | grep -E -A12 'BUG:|WARNING:|KASAN|UBSAN|possible circular|inconsistent lock' | head -n 80 | sed 's/^/sns-cycle:   dmesg: /'
check "kernel log clean" "[ $p = 0 ]"
say "RESULT pass=$NP fail=$NF"
[ "$NF" = 0 ]
