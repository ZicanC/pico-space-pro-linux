#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
#
# drv-ipc test payload (B1 psl_vivian_pci, B2a psl_vivian_mbox, B2b psl_liteipc)
# for the stage B test initramfs (/payload/run.sh, busybox sh).
# Driven by kernel command line options (set by drivers/psl_vivian_pci/test/run-tests.sh):
#   bringup.bdf=BDF          endpoint (from stock/bringup/lib.sh)
#   drvipc.mode=basic|linkdown
#   drvipc.msitest=S         virtual second at which the scenario fires "msi-test" (basic)
#   drvipc.linkdown=S drvipc.linkup=S   scenario times of link-down / link-up (linkdown)
#   drvipc.cycles=N          PCI remove/rescan cycles (basic, default 3)
#   drvipc.gate=0|1          also run the 120 s domain-2 gating send (default 1)
# Every check prints "drvipc: PASS <name> ..." or "drvipc: FAIL <name> ...";
# the last line is "drvipc: RESULT pass=<n> fail=<m>".
arg() { sed -n "s/.*[ ^]$1=\([^ ]*\).*/\1/p" /proc/cmdline | tail -n1; }
BDF=$(arg bringup.bdf); BDF=${BDF:-0000:00:02.0}
MODE=$(arg drvipc.mode); MODE=${MODE:-basic}
MSIAT=$(arg drvipc.msitest)
LDAT=$(arg drvipc.linkdown)
LUAT=$(arg drvipc.linkup)
CYCLES=$(arg drvipc.cycles); CYCLES=${CYCLES:-3}
GATE=$(arg drvipc.gate); GATE=${GATE:-1}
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
# wait_uptime S: sleep until /proc/uptime >= S
wait_uptime() {
	while [ "$(awk -v u="$(up)" -v s="$1" 'BEGIN{print (u >= s)}')" = 0 ]; do usleep 100000; done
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

say "start mode=$MODE uptime=$(up) bdf=$BDF"
[ -e "$KML" ] && echo clear > "$KML"
if wait_stack 30; then pass "probe: psl_vivian_pci + mbox + liteipc bound, 32 MSI, 18 psl-ipc irqs"; else fail "probe"; fi
show
check "msi enabled_vectors 32" '[ "$(nmsi)" = 32 ]'
grep -E "psl-ipc|ITS-PCI-MSI-$BDF" /proc/interrupts
dumpdbg
check "iatu: 9 windows programmed (info iatu_ok)" 'grep -q "iatu_ok 1" $DBG/info'
check "vector owners 11..28 = psl_vivian_mbox" '[ "$(grep -c "owner psl_vivian_mbox" $DBG/info)" = 18 ]'
check "providers registered" 'grep -q "provider 0 psl_vivian.ipc" $DBG/info && grep -q "provider 1 psl_vivian.liteipc" $DBG/info'

if [ "$MODE" = basic ]; then
	# ---- msi-test hook: every requested vector (11..28) exactly +1
	if [ -n "$MSIAT" ]; then
		if [ "$(awk -v u="$(up)" -v s="$MSIAT" 'BEGIN{print (u < s)}')" = 1 ]; then
			for v in $(seq 11 28); do eval "b$v=\$(vcount $v)"; done
			wait_uptime "$(awk -v s="$MSIAT" 'BEGIN{print s + 1.5}')"
			bad=""
			for v in $(seq 11 28); do
				eval "b=\$b$v"; a=$(vcount "$v")
				[ "$a" = $((b + 1)) ] || bad="$bad v$v:$b->$a"
			done
			check "msi-test: vectors 11..28 each +1 (${bad:-all})" '[ -z "$bad" ]'
			grep "ITS-PCI-MSI-$BDF" /proc/interrupts
			grep -E '^\(4,|^\(2,' "$DBG/mbox"
		else
			say "SKIP msi-test: payload started after the scenario time $MSIAT s"
		fi
	fi

	# ---- liteipc / mailbox transmit paths against the device model
	lsend "20100001"
	check "open of a virtio channel (2,0) refused" 'echo "$LRES" | grep -q "open -22"'
	lsend "10100001 11 22"
	check "domain 1 register-mode send without tx-ack -> -ETIMEDOUT after ~1 s" \
		'echo "$LRES" | grep -q "send -110" && [ "$LMS" -ge 900 ] && [ "$LMS" -le 1600 ]'
	echo 1 > "$DBG/stall"
	lsend "10100001 33"
	check "stalled: send -> -EBUSY at once" 'echo "$LRES" | grep -q "send -16" && [ "$LMS" -le 300 ]'
	echo 0 > "$DBG/stall"
	check "stall cleared" 'grep -q "stalled 0" $DBG/info'
	lsend "50100001 55"
	say "domain 5 (poll, no tx-ack) result: $LRES"
	check "domain 5 send completes by SEND != 1 polling" 'echo "$LRES" | grep -q "send 0 "'
	if [ "$GATE" = 1 ]; then
		lsend "22231308 1 2 3 4"
		check "domain 2 send waits for the handshake gate (120 s after probe) then register mode" \
			'echo "$LRES" | grep -q "send -110" && [ "$LMS" -ge 1000 ]'
		grep -E "^rx|regmode|^tx" "$DBG/liteipc"
	fi
	dumpdbg

	# ---- remove / rescan cycles
	kmemleak_scan before-cycles
	KML0=${KMLN:-0}
	ok=0
	cyc=1
	while [ "$cyc" -le "$CYCLES" ]; do
		echo 1 > "$D/remove"
		gone=1; [ -e "$D" ] && gone=0
		[ -z "$(aux_dev ipc)" ] || gone=0
		echo 1 > /sys/bus/pci/rescan
		if [ "$gone" = 1 ] && wait_stack 20; then ok=$((ok + 1)); else say "cycle $cyc failed (gone=$gone)"; show; fi
		cyc=$((cyc + 1))
	done
	check "remove/rescan $CYCLES cycles (all came back)" '[ "$ok" = "$CYCLES" ]'
	echo "$BDF" > /sys/bus/pci/drivers/psl_vivian_pci/unbind
	check "driver unbind: no aux devices left" '[ -z "$(ls /sys/bus/auxiliary/devices 2>/dev/null)" ] && [ "$(nmsi)" = 0 ]'
	echo "$BDF" > /sys/bus/pci/drivers/psl_vivian_pci/bind
	check "driver bind again" 'wait_stack 20'

	# ---- module unload / reload (shuffled order)
	rmmod psl_liteipc; r1=$?
	check "rmmod psl_liteipc (aux device stays, unbound)" '[ $r1 = 0 ] && [ -n "$(aux_dev liteipc)" ] && [ "$(drv_of "$(aux_dev liteipc)")" = - ]'
	rmmod psl_vivian_mbox; r2=$?
	check "rmmod psl_vivian_mbox (vectors released)" '[ $r2 = 0 ] && [ -z "$(aux_dev liteipc)" ] && [ "$(grep -c psl-ipc /proc/interrupts)" = 0 ]'
	rmmod psl_vivian_pci; r3=$?
	check "rmmod psl_vivian_pci (endpoint unbound, MSI off)" '[ $r3 = 0 ] && [ "$(drv_of "$D")" = - ] && [ "$(nmsi)" = 0 ]'
	check "no psl modules left" '! grep -q "^psl_" /proc/modules'
	kmodload "$(ls /modules/*-psl_liteipc.ko)"
	kmodload "$(ls /modules/*-psl_vivian_pci.ko)" iatu_strict=0
	kmodload "$(ls /modules/*-psl_vivian_mbox.ko)"
	check "reload in order liteipc, pci, mbox: stack comes up" 'wait_stack 20'
	show
	kmemleak_scan after-cycles
	check "kmemleak: no new unreferenced objects" '[ "${KMLN:-0}" -le "$KML0" ]'
fi

if [ "$MODE" = linkdown ]; then
	wait_uptime "$(awk -v s="$LDAT" 'BEGIN{print s + 0.5}')"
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
	wait_uptime "$(awk -v s="$LUAT" 'BEGIN{print s + 0.5}')"
	echo 1 > /sys/bus/pci/rescan
	check "rescan after link-up: stack comes back (new link cycle)" 'wait_stack 20'
	check "new binding: link_down 0" 'grep -q "link_down 0" $DBG/info'
	lsend "10100001 79"
	check "new binding: send reaches the device again (-ETIMEDOUT, no tx-ack in the model)" 'echo "$LRES" | grep -q "send -110"'
	dumpdbg
fi

say "kernel warnings: $(dmesg | grep -cE 'WARNING:|BUG:|KASAN|kmemleak:|possible circular|inconsistent lock|UBSAN')"
dmesg | grep -E 'WARNING:|BUG:|KASAN|possible circular|inconsistent lock|UBSAN' | head -n 20
say "RESULT pass=$NPASS fail=$NFAIL"
