#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
#
# drv-ipc test payload (B1 psl_vivian_pci, B2a psl_vivian_mbox, B2b psl_liteipc)
# for the stage B test initramfs (/payload/run.sh, busybox sh).
# Driven by kernel command line options (set by drivers/psl_vivian_pci/test/run-tests.sh):
#   bringup.bdf=BDF          endpoint (from stock/bringup/lib.sh)
#   drvipc.mode=basic|linkdown|gate|ringfull|hsdup
#   drvipc.msitest=S         virtual second at which the scenario fires "msi-test" (basic)
#   drvipc.ipcstall=S        scenario "ipc-stall on" at S, "ipc-stall off" at S+3 (basic)
#   drvipc.heartbeat=S       scenario "heartbeat on" at S, "suspend" at S+1 (basic)
#   drvipc.linkdown=S drvipc.linkup=S   scenario times of link-down / link-up (linkdown)
#   drvipc.cycles=N          PCI remove/rescan cycles (basic, default 3)
#   drvipc.rmem=1            the endpoint has a DT memory-region: expect it attached (stock DTB)
#   drvipc.hsdelay=S         device property hs-delay in seconds (gate: the handshake starts
#                            S s after vector 13 is unmasked; domain-2 sends must wait for it)
#   drvipc.stallon=S drvipc.stalloff=S  ringfull: device ipc-stall window (memory-mode doorbells
#                            ignored, AP->V ring 3 fills up)
# Every check prints "drvipc: PASS <name> ..." or "drvipc: FAIL <name> ...";
# the last line is "drvipc: RESULT pass=<n> fail=<m>".
arg() { sed -n "s/.*[ ^]$1=\([^ ]*\).*/\1/p" /proc/cmdline | tail -n1; }
BDF=$(arg bringup.bdf); BDF=${BDF:-0000:00:02.0}
MODE=$(arg drvipc.mode); MODE=${MODE:-basic}
MSIAT=$(arg drvipc.msitest)
LDAT=$(arg drvipc.linkdown)
LUAT=$(arg drvipc.linkup)
CYCLES=$(arg drvipc.cycles); CYCLES=${CYCLES:-3}
STALLAT=$(arg drvipc.ipcstall)
HBAT=$(arg drvipc.heartbeat)
STON=$(arg drvipc.stallon)
STOFF=$(arg drvipc.stalloff)
RMEM=$(arg drvipc.rmem)
HSDELAY=$(arg drvipc.hsdelay)
D=/sys/bus/pci/devices/$BDF
DBG=/sys/kernel/debug/psl_vivian
KML=/sys/kernel/debug/kmemleak
NPASS=0
NFAIL=0

say() { echo "drvipc: $*"; }
up() { cut -d' ' -f1 /proc/uptime; }
pass() { NPASS=$((NPASS + 1)); say "PASS $*"; }
fail() { NFAIL=$((NFAIL + 1)); say "FAIL $*"; }
check() { # name condition-string
	if eval "$2"; then pass "$1"; else fail "$1 [$2]"; fi
}
# vnow: QEMU virtual clock in seconds (scenario events are scheduled on it); /proc/uptime
# starts later, by seconds on the debug kernel under -icount. Fallback: uptime.
vnow() { if [ -x /payload/bin/vclock ]; then /payload/bin/vclock; else up; fi; }
# wait_uptime S: sleep until the virtual clock >= S (one long sleep: an idle guest lets the
# icount clock jump; polling would keep a slow debug kernel busy)
wait_uptime() {
	local us
	while :; do
		us=$(awk -v u="$(vnow)" -v s="$1" 'BEGIN{d = s - u; if (d > 0) printf "%d", d * 1000000 + 20000; else print 0}')
		case "$us" in ''|0) return 0 ;; esac
		usleep "$us"
	done
}
ms_since() { awk -v a="$1" -v b="$(up)" 'BEGIN{printf "%d", (b - a) * 1000}'; }

drv_of() { [ -L "$1/driver" ] && basename "$(readlink "$1/driver")" || echo -; }
nmsi() { ls "$D/msi_irqs" 2>/dev/null | wc -l; }
aux_dev() { ls -d /sys/bus/auxiliary/devices/psl_vivian.$1.* 2>/dev/null | head -n1; }

# endpoint fully up: B1 bound, 32 MSI, mbox + liteipc bound, 18 psl-ipc irqs
stack_ok() {
	local a
	[ "$(drv_of "$D")" = psl_vivian_pci ] || return 1
	[ "$(nmsi)" = 32 ] || return 1
	a=$(aux_dev ipc); [ -n "$a" ] && [ "$(drv_of "$a")" = psl_vivian_mbox ] || return 1
	a=$(aux_dev liteipc); [ -n "$a" ] && [ "$(drv_of "$a")" = psl_liteipc ] || return 1
	[ -n "$(aux_dev virtio)" ] && [ -n "$(aux_dev lq)" ] || return 1
	[ "$(grep -c 'psl-ipc' /proc/interrupts)" = 18 ] || return 1
	return 0
}
wait_stack() { # timeout_s
	local w=0
	while [ "$w" -lt $(($1 * 10)) ]; do stack_ok && return 0; usleep 100000; w=$((w + 1)); done
	return 1
}
show() {
	local a x
	say "endpoint $BDF driver=$(drv_of "$D") msi=$(nmsi) aux: $(ls /sys/bus/auxiliary/devices 2>/dev/null | tr '\n' ' ')"
	for a in ipc virtio lq liteipc; do x=$(aux_dev $a); [ -n "$x" ] && say "  $(basename "$x") driver=$(drv_of "$x")"; done
}
# vector -> count from /proc/interrupts (ITS-PCI-MSI-<bdf> lines: "irq: count chip hwirq Edge name")
vcount() { grep "ITS-PCI-MSI-$BDF" /proc/interrupts | awk -v v="$1" '$4 == v {print $2}'; }
# liteipc test hook: lsend "<hex words>" -> sets LRES (result line) and LMS (elapsed ms)
lsend() {
	local t0
	t0=$(up)
	echo "$1" > "$DBG/liteipc_send"
	LMS=$(ms_since "$t0")
	LRES=$(cat "$DBG/liteipc_send")
	say "liteipc_send '$1' -> $LRES (${LMS} ms)"
}
after() { awk -v s="$1" -v d="$2" 'BEGIN{print s + d}'; }
hs_done() { grep -q "^handshake done .* mem_ready 1" "$DBG/mbox"; }
wait_hs() { # timeout_s
	local w=0
	while [ "$w" -lt $(($1 * 10)) ]; do hs_done && return 0; usleep 100000; w=$((w + 1)); done
	return 1
}
mbox_tx() { # "(d,c)" -> tx count
	grep -F "$1" "$DBG/mbox" | sed -n 's/.* tx \([0-9]*\) .*/\1/p'
}
dumpdbg() {
	local f
	for f in info mbox liteipc; do
		[ -e "$DBG/$f" ] || continue
		echo "----- debugfs psl_vivian/$f"
		cat "$DBG/$f"
	done
}
kmemleak_scan() { # tag
	local n
	[ -e "$KML" ] || return 0
	echo scan > "$KML"; sleep 1; echo scan > "$KML"
	n=$(grep -c 'unreferenced object' "$KML")
	say "kmemleak $1: $n unreferenced object(s)"
	[ "$n" = 0 ] || head -n 60 "$KML"
	KMLN=$n
}

say "start mode=$MODE uptime=$(up) vclock=$(vnow) bdf=$BDF"
[ -e "$KML" ] && echo clear > "$KML"
if wait_stack 30; then pass "probe: psl_vivian_pci + mbox + liteipc bound, 32 MSI, 18 psl-ipc irqs"; else fail "probe"; fi
show
check "msi enabled_vectors 32" '[ "$(nmsi)" = 32 ]'
grep -E "psl-ipc|ITS-PCI-MSI-$BDF" /proc/interrupts
check "iatu: 9 windows programmed and read back enabled (iatu_ok)" 'grep -q "iatu_ok 1" $DBG/info'
check "vector owners 11..28 = psl_vivian_mbox" '[ "$(grep -c "owner psl_vivian_mbox" $DBG/info)" = 18 ]'
check "providers registered" 'grep -q "provider 0 psl_vivian.ipc" $DBG/info && grep -q "provider 1 psl_vivian.liteipc" $DBG/info'
say "DT of_node of the endpoint: $(cat "$D/of_node/name" 2>/dev/null || echo none), $(grep -o 'rmem [01]' $DBG/info)"
[ "$RMEM" = 1 ] && check "DT memory-region 0 attached (dedicated CMA)" 'grep -q "rmem 1" $DBG/info'

if [ "$MODE" = gate ]; then
	# handshake delayed by the device (hs-delay): a domain-2 send issued now must wait for it
	t0=$(up)
	check "handshake not done yet at payload start" '! hs_done'
	lsend "222313f0 1 2"
	check "domain-2 send waited for the handshake, then went out in memory mode" \
		'echo "$LRES" | grep -q "send 0 " && hs_done && [ "$LMS" -ge $((HSDELAY * 1000 - 3000)) ] && [ "$(mbox_tx "(2,2)")" -ge 2 ]'
	grep -E "^handshake|^\(2,2\)|^\(4,0\)|^\(4,2\)" "$DBG/mbox"
	grep -E "^rx|regmode" "$DBG/liteipc"
	dumpdbg
fi

if [ "$MODE" = ringfull ]; then
	# AP->V ring 3 ((2,1)) fills up while the device ignores doorbells (device-spec 6.2:
	# full = (w+1) % 254 == r): 253 elements go in, the 254th send waits 1 s -> -ETIMEDOUT;
	# after ipc-stall off the next doorbell lets the device drain the ring.
	check "handshake done" 'wait_hs 10'
	wait_uptime "$(after "$STON" 0.5)"
	lsend "burst 254 212313f1 7"
	check "ring 3 full after 253 elements, 254th send -> -ETIMEDOUT" 'echo "$LRES" | grep -q "sent 253 of 254 first_error -110"'
	grep -E "^\(2,1\)" "$DBG/mbox"
	wait_uptime "$(after "$STOFF" 0.5)"
	lsend "burst 2 212313f1 8"
	check "after ipc-stall off: device drained ring 3, sends go through" 'echo "$LRES" | grep -q "sent 2 of 2 first_error 0"'
	grep -E "^\(2,1\)" "$DBG/mbox"
fi

if [ "$MODE" = hsdup ]; then
	# device re-sends its request every 1 ms until ring info (hs-retry=1): repeated requests
	# must not break the handshake (driver-plan 4.1)
	check "handshake done despite repeated requests" 'wait_hs 15'
	grep -E "^handshake" "$DBG/mbox"
	lsend "222313f0 1"
	check "memory-mode send on (2,2) after the handshake" 'echo "$LRES" | grep -q "send 0 "'
	lsend "10100001 1"
	check "register-mode send on (1,0)" 'echo "$LRES" | grep -q "send 0 "'
	dumpdbg
fi

if [ "$MODE" = basic ]; then
	# ---- memory-mode handshake with the device (device-spec 6.6)
	check "handshake done, memory mode (2,0..2)/(4,0..2)" 'wait_hs 10'
	a55() { grep -q "^(4,0) .* mem client 0 .* early 1/1" $DBG/mbox; }
	w=0; while [ "$w" -lt 50 ] && ! a55; do usleep 100000; w=$((w + 1)); done
	check "0xa55 on (4,0) kept in the early buffer (no virtio client bound)" 'a55'
	check "rings: (2,0..2) and (4,0..2) in memory mode" '[ "$(grep -cE "^\((2|4),[012]\) .* mem" $DBG/mbox)" = 6 ]'
	dumpdbg
	# ---- msi-test hook: every requested vector (11..28) exactly +1
	if [ -n "$MSIAT" ]; then
		if [ "$(awk -v u="$(vnow)" -v s="$MSIAT" 'BEGIN{print (u < s - 4)}')" = 1 ]; then
			# one read of /proc/interrupts on each side: process spawns cost virtual time
			# under -icount (much on the debug kernel), a per-vector loop would straddle the event
			wait_uptime "$(after "$MSIAT" -4)"
			cat /proc/interrupts > /tmp/irq.before
			wait_uptime "$(after "$MSIAT" 4)"
			cat /proc/interrupts > /tmp/irq.after
			bad=$(awk -v bdf="ITS-PCI-MSI-$BDF" '
				FNR == NR { if (index($0, bdf) && $4 >= 11 && $4 <= 28) b[$4] = $2; next }
				index($0, bdf) && $4 >= 11 && $4 <= 28 { seen[$4] = 1; if ($2 != b[$4] + 1) printf " v%s:%s->%s", $4, b[$4], $2 }
				END { for (v = 11; v <= 28; v++) if (!(v in seen)) printf " v%d:missing", v }' /tmp/irq.before /tmp/irq.after)
			check "msi-test: vectors 11..28 each +1 (${bad:-all})" '[ -z "$bad" ]'
			grep "ITS-PCI-MSI-$BDF" /proc/interrupts
			grep -E '^\(4,|^\(2,' "$DBG/mbox"
		else
			say "SKIP msi-test: payload too late for the scenario time $MSIAT s"
		fi
	fi

	# ---- liteipc / mailbox transmit paths against the device model
	lsend "20100001"
	check "open of a virtio channel (2,0) refused" 'echo "$LRES" | grep -q "open -22"'
	lsend "10100001 11 22"
	check "domain 1 register-mode send acknowledged (tx-ack MSI 26)" 'echo "$LRES" | grep -q "send 0 " && [ "$(mbox_tx "(1,0)")" = 1 ]'
	lsend "30100001 31"
	check "domain 3 register-mode send acknowledged (tx-ack MSI 23)" 'echo "$LRES" | grep -q "send 0 " && [ "$(mbox_tx "(3,0)")" = 1 ]'
	lsend "50100001 55"
	check "domain 5 send completes by SEND != 1 polling (no tx-ack)" 'echo "$LRES" | grep -q "send 0 " && [ "$(mbox_tx "(5,0)")" = 1 ]'
	n22=$(mbox_tx "(2,2)")
	lsend "222313f0 1 2"
	check "domain 2 send after the handshake goes through ring 5 (memory mode)" 'echo "$LRES" | grep -q "send 0 " && [ "$(mbox_tx "(2,2)")" = $((n22 + 1)) ] && [ "$LMS" -le 2500 ]'
	lsend "212313f1 5"
	check "domain 2 channel 1 send through ring 3 (memory mode)" 'echo "$LRES" | grep -q "send 0 " && [ "$(mbox_tx "(2,1)")" = 1 ]'
	echo 1 > "$DBG/stall"
	lsend "10100001 33"
	check "AP stall (psl_vivian/stall): send -> -EBUSY at once" 'echo "$LRES" | grep -q "send -16" && [ "$LMS" -le 300 ]'
	echo 0 > "$DBG/stall"
	check "stall cleared" 'grep -q "stalled 0" $DBG/info'
	if [ -n "$STALLAT" ]; then
		wait_uptime "$(after "$STALLAT" 0.5)"
		lsend "32100001 66"
		check "device ipc-stall: register-mode send without tx-ack -> -ETIMEDOUT after ~1 s" \
			'echo "$LRES" | grep -q "send -110" && [ "$LMS" -ge 900 ] && [ "$LMS" -le 1700 ]'
		wait_uptime "$(after "$STALLAT" 3.5)"
		lsend "32100001 67"
		say "after ipc-stall off, (3,2) again (the model keeps SEND=1 of the stalled doorbell): $LRES"
		lsend "10100001 68"
		check "after ipc-stall off: other channels work" 'echo "$LRES" | grep -q "send 0 "'
	fi
	if [ -n "$HBAT" ]; then
		wait_uptime "$(after "$HBAT" 1.5)"
		check "suspend request 0x22131309 via ring 4 reached liteipc (unmatched, chain notified)" \
			'grep -q "suspend_req 1" $DBG/liteipc && grep -q "unmatched .* (4,1) w=\[0x22131309" $DBG/liteipc'
		check "(4,1) received in memory mode" 'grep -qE "^\(4,1\) .* mem .* rx [1-9]" $DBG/mbox'
		lsend "wait 22231003 15000"
		check "heartbeat 0x22231003 via ring 6 delivered to a context ((4,2) demux to the client)" \
			'echo "$LRES" | grep -q "reply 0 w=\[0x22231003,0x2,"'
		grep -E "^unmatched|^ctx|suspend" "$DBG/liteipc"
	fi
	dumpdbg

	# ---- remove / rescan cycles (each one is a new link cycle with a new handshake)
	kmemleak_scan before-cycles
	KML0=${KMLN:-0}
	ok=0
	hsok=0
	cyc=1
	while [ "$cyc" -le "$CYCLES" ]; do
		echo 1 > "$D/remove"
		gone=1; [ -e "$D" ] && gone=0
		[ -z "$(aux_dev ipc)" ] || gone=0
		echo 1 > /sys/bus/pci/rescan
		if [ "$gone" = 1 ] && wait_stack 20; then ok=$((ok + 1)); else say "cycle $cyc failed (gone=$gone)"; show; fi
		wait_hs 10 && hsok=$((hsok + 1))
		cyc=$((cyc + 1))
	done
	check "remove/rescan $CYCLES cycles (all came back)" '[ "$ok" = "$CYCLES" ]'
	check "handshake redone in each new link cycle ($hsok/$CYCLES)" '[ "$hsok" = "$CYCLES" ]'
	echo "$BDF" > /sys/bus/pci/drivers/psl_vivian_pci/unbind
	check "PCI driver unbind: no aux devices left, MSI off" '[ -z "$(ls /sys/bus/auxiliary/devices 2>/dev/null)" ] && [ "$(nmsi)" = 0 ]'
	echo "$BDF" > /sys/bus/pci/drivers/psl_vivian_pci/bind
	check "PCI driver bind again" 'wait_stack 20 && wait_hs 10'
	IPC=$(basename "$(aux_dev ipc)")
	echo "$IPC" > /sys/bus/auxiliary/drivers/psl_vivian_mbox/unbind
	check "mbox driver unbind: liteipc aux device gone, vectors free, BME off (ring freed)" '[ -z "$(aux_dev liteipc)" ] && [ "$(grep -c psl-ipc /proc/interrupts)" = 0 ] && grep -q "provider 1 -" $DBG/info && grep -q "bme 0" $DBG/info'
	echo "$IPC" > /sys/bus/auxiliary/drivers/psl_vivian_mbox/bind
	check "mbox driver bind again: BME on, liteipc binds, new handshake" 'wait_stack 20 && wait_hs 10 && grep -q "bme 1" $DBG/info'

	# ---- module unload / reload (dependency order: pci <- mbox <- liteipc)
	rmmod psl_liteipc; r1=$?
	check "rmmod psl_liteipc (aux device stays, unbound)" '[ $r1 = 0 ] && [ -n "$(aux_dev liteipc)" ] && [ "$(drv_of "$(aux_dev liteipc)")" = - ]'
	rmmod psl_vivian_mbox; r2=$?
	check "rmmod psl_vivian_mbox (vectors released)" '[ $r2 = 0 ] && [ -z "$(aux_dev liteipc)" ] && [ "$(grep -c psl-ipc /proc/interrupts)" = 0 ]'
	rmmod psl_vivian_pci; r3=$?
	check "rmmod psl_vivian_pci (endpoint unbound, MSI off)" '[ $r3 = 0 ] && [ "$(drv_of "$D")" = - ] && [ "$(nmsi)" = 0 ]'
	check "no psl modules left" '! grep -q "^psl_" /proc/modules'
	kmodload "$(ls /modules/*-psl_vivian_pci.ko)" iatu_strict=1
	kmodload "$(ls /modules/*-psl_vivian_mbox.ko)"
	kmodload "$(ls /modules/*-psl_liteipc.ko)"
	check "reload (pci with iatu_strict=1, mbox, liteipc): stack comes up, handshake" 'wait_stack 20 && wait_hs 10'
	show
	kmemleak_scan after-cycles
	check "kmemleak: no new unreferenced objects" '[ "${KMLN:-0}" -le "$KML0" ]'
fi

if [ "$MODE" = linkdown ]; then
	check "handshake done before the link goes down" 'wait_hs 10'
	wait_uptime "$(after "$LDAT" 0.5)"
	say "after link-down (uptime $(up))"
	lsend "10100001 77"
	check "link down: send fails with -EIO at once" 'echo "$LRES" | grep -q "send -5" && [ "$LMS" -le 500 ]'
	usleep 200000
	check "link down latched by psl_vivian_pci" 'grep -q "link_down 1" $DBG/info'
	grep -E "^handshake" "$DBG/mbox"
	lsend "10100001 78"
	check "after the latch: send -> -ENODEV" 'echo "$LRES" | grep -q "send -19"'
	echo 1 > "$D/remove"
	check "PCI remove while the link is down" '[ ! -e "$D" ]'
	wait_uptime "$(after "$LUAT" 0.5)"
	echo 1 > /sys/bus/pci/rescan
	check "rescan after link-up: stack comes back (new link cycle)" 'wait_stack 20'
	check "new binding: link_down 0" 'grep -q "link_down 0" $DBG/info'
	check "new link cycle: handshake again" 'wait_hs 10'
	lsend "10100001 79"
	check "new binding: send acknowledged again" 'echo "$LRES" | grep -q "send 0 "'
	dumpdbg
fi

# real findings only (DMA-API errors come with a WARNING; its two boot info lines do not count)
KW='WARNING:|BUG:|KASAN:|kmemleak: [0-9]+ new suspected|possible circular|inconsistent lock|UBSAN:|DMA-API: .*(leak|wrong|failed|not mapped)'
say "kernel warnings: $(dmesg | grep -cE "$KW")"
dmesg | grep -E "$KW" | head -n 20
say "RESULT pass=$NPASS fail=$NFAIL"
