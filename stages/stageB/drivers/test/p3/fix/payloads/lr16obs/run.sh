#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
# P3 fix payload "lr16obs" (key: fix): observe the LiteRPC endpoint device numbering and the
# name-service endpoint before / after a PCI remove + rescan, on any configuration (runtime
# observation of the stock modules is the reference, no code inspection):
#   O1 plain remove/rescan; O2 with an endpoint held open (ft sink); O3 abi-tests --only lr16.
. /payload/lib.sh
start lr16obs
dump() {
	say "  [$1] t=$(up) devs: $(ls /dev | grep -E '^literpc' | tr '\n' ' ')"
	for e in /sys/class/literpc/*; do
		[ -e "$e" ] || continue
		n=$(basename "$e"); p=$(basename "$(readlink -f "$e/device" 2>/dev/null)")
		say "    $n parent=$(basename "$(dirname "$(readlink -f "$e")")") dev=$p name=$(cat "$e/ept_name" 2>/dev/null || cat "$e/device/name" 2>/dev/null) addr=$(cat "$e/addr" 2>/dev/null)"
	done
	ls /sys/class/literpc/literpc_ctrl0 2>/dev/null | tr '\n' ' ' | sed 's/^/flt:     ctrl0 children: /'; echo
}
wait_up 60 && pass "O0 stack up" || fail "O0 stack up"
dump O0
echo 1 > $D/remove; wait_gone 20; dump O1-removed
echo 1 > /sys/bus/pci/rescan; wait_up 60 && pass "O1 back" || fail "O1 back"; dump O1-rescanned
ft sink lr16x 200 > /tmp/sink.out 2>&1 & spid=$!; usleep 800000; say "O2 $(cat /tmp/sink.out)"; dump O2-held
echo 1 > $D/remove; usleep 3000000; dump O2-removed
echo 1 > /sys/bus/pci/rescan; wait_up 60 && pass "O2 back" || fail "O2 back"; dump O2-rescanned
kill $spid 2>/dev/null; wait $spid 2>/dev/null; usleep 500000; dump O2-killed
abi-tests --wait 30 --no-traps --disruptive --only lr16 2>&1 | sed 's/^/flt:   O3: /'
dump O3-after
reports
