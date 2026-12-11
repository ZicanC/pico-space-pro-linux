#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
# P3 fault payload "ipcstall" (key: faults), scenario file scen/stalloff.txt ("ipc-stall off"
# at 30/60/90/120/150/180 s virtual time; no-op unless a stall is active).
#  S1 device ipc-stall (memory mode): a sim_ctl call issued during the stall completes after
#     "ipc-stall off" (doorbell delivered late, device-spec 16 / p3-reference 2)
#  S2 a call that times out during the stall; late delivery of the request after its client
#     is gone; looping client across the stall; next call gets its own reply
#  S3 (clean-room) client killed during the stall, PCI unbind during the stall, bind while still
#     stalled (handshake ring info unacknowledged), recovery after "ipc-stall off"
#  S4 AP-side PCIe stall (testctl) under a looping client; unbind/bind while AP-stalled
. /payload/lib.sh
start ipcstall
fcheck initial
# ------------------------------------------------------------------ S1
wait_until 22
say "S1 $(sc 'ipc-stall on')"
# raw call to sim_ctl_svr at its fixed V address 0x410 (no name lookup, 20 s reply timeout)
t0=$(up); o=$(timeout 30 ft call 410 'echo s1' 20000 2>&1); r=$?; t1=$(up)
say "S1 raw sim_ctl call issued during the stall ($t0..$t1): rc=$r $o"
check "S1 call issued during the stall completes after ipc-stall off (t1=$t1 >= 29+$TOFS)" '[ $r = 0 ] && echo "$o" | grep -q " s1 t=" && [ "${t1%.*}" -ge $((29 + TOFS)) ]'
o=$(timeout 10 copro-cli lq-info TestQueue 2>&1); r=$?
say "S1 lq-info after: rc=$r $o"
# ------------------------------------------------------------------ S2
wait_until 44
say "S2 $(sc 'ipc-stall on')"
ft nsloop 24 > /tmp/ns.out 2>&1 &
nspid=$!
o=$(timeout 10 copro-cli lq-info TestQueue 2>&1); r=$?
check "S2 LiteQueue ioctl (local, no IPC) unaffected by the device stall ($o)" '[ $r = 0 ]'
t0=$(up); o=$(timeout 20 ft call 410 'echo s2' 10000 2>&1); r=$?; t1=$(up)
say "S2 raw sim_ctl call during the stall ($t0..$t1): rc=$r $o"
check "S2 call during a 15 s stall times out in user space (10 s) without hanging" '[ $r != 0 ] && [ "${t1%.*}" -lt $((60 + TOFS)) ]'
wait_until 62
o=$(sc 'echo after-s2'); r=$?
check "S2 after ipc-stall off + late delivery: next call gets its own reply ($o)" '[ $r = 0 ] && echo "$o" | grep -q "reply=after-s2\$"'
wait $nspid; say "S2 nsloop: $(tr '\n' '|' < /tmp/ns.out)"
check "S2 looping client recovered after the stall" 'grep -q recovered /tmp/ns.out && grep -q failing_at_end=0 /tmp/ns.out'
dmesg | tail -n 12 | sed 's/^/flt:   S2 dmesg: /'
# ------------------------------------------------------------------ S3
if [ "$STACK" = psl ]; then
	wait_until 64
	say "S3 $(sc 'ipc-stall on')"
	p3-simctl 'echo s3' > /tmp/k.out 2>&1 &
	pid=$!; usleep 1000000; kill -9 $pid; wait $pid 2>/dev/null
	say "S3 killed a client blocked in the stall: $(cat /tmp/k.out)"
	ft blockread 60 > /tmp/br.out 2>&1 &
	brpid=$!; usleep 1000000
	t0=$(up); unbind; r=$?; t1=$(up)
	say "S3 unbind during the device stall rc=$r ($t0..$t1)"
	check "S3 unbind during the stall completes (< 15 s) and the stack is gone" '[ $(( ${t1%.*} - ${t0%.*} )) -lt 15 ] && wait_gone 10'
	wait $brpid; say "S3 blocked reader: $(tr '\n' '|' < /tmp/br.out)"
	check "S3 blocked reader woken by the unbind" 'grep -q "alarmed=0" /tmp/br.out'
	wait_until 76
	bind
	usleep 8000000
	say "S3 bound while still stalled (off at 90):"; showstate
	dmesg | grep -E "handshake|psl_vivian_mbox" | tail -n 12 | sed 's/^/flt:   S3 dmesg: /'
	wait_until 91
	fcheck "S3 after ipc-stall off (bind happened during the stall)" 40
	dmesg | grep -E "handshake|psl_vivian_mbox|literpc|LiteQueue" | grep -v "domain-2 send" | tail -n 14 | sed 's/^/flt:   S3 dmesg: /'
	say "S3 device view: $(timeout 20 ft call 410 x-ipc-state 3000 2>&1)"
	if ! stack_up; then
		unbind; wait_gone 10; bind
		fcheck "S3 recovery by rebind after the stall" 40
	fi
fi
# ------------------------------------------------------------------ S4
ft nsloop 8 > /tmp/ns.out 2>&1 &
nspid=$!; usleep 2000000
echo 1 > $STALL; usleep 2000000
o=$(timeout 10 copro-cli lq-info TestQueue 2>&1); r=$?
say "S4 lq-info under AP stall: rc=$r $o"
echo 0 > $STALL
wait $nspid; say "S4 nsloop across the AP stall: $(tr '\n' '|' < /tmp/ns.out)"
check "S4 looping client saw the AP stall and recovered" 'grep -q recovered /tmp/ns.out && grep -q failing_at_end=0 /tmp/ns.out'
if [ "$STACK" = psl ]; then
	echo 1 > $STALL
	unbind; wait_gone 10; bind
	fcheck "S4 rebind after unbind while AP-stalled" 30
	say "S4 stall after rebind: $(cat $STALL) b1=$(cat $DBG/psl_vivian/stall 2>/dev/null)"
	check "S4 stall flag does not survive the rebind" '[ "$(cat $DBG/psl_vivian/stall)" = 0 ]'
	echo 0 > $STALL
fi
fcheck final 30
showstate
reports
