# SPDX-License-Identifier: GPL-2.0
# lib.sh - helpers of the P3 fault payloads (key: faults), busybox sh, sourced by run.sh.
# Works on the stock stack (a) and the clean-room stack (b, c).
export PATH=/payload/bin:/bin:/sbin
BDF=$(sed -n 's/.*bringup\.bdf=\([^ ]*\).*/\1/p' /proc/cmdline); BDF=${BDF:-0000:00:02.0}
D=/sys/bus/pci/devices/$BDF
KML=/sys/kernel/debug/kmemleak
DBG=/sys/kernel/debug
STALL=$DBG/psl_copro_testctl/stall
LQST=$DBG/copro_litequeue/state
NP=0 NF=0
say() { echo "flt: $*"; }
pass() { NP=$((NP + 1)); say "PASS $*"; }
fail() { NF=$((NF + 1)); say "FAIL $*"; }
check() { if eval "$2"; then pass "$1"; else fail "$1 [$2]"; fi; }
up() { cut -d' ' -f1 /proc/uptime; }
upi() { cut -d. -f1 /proc/uptime; }
drv_of() { [ -L "$1/driver" ] && basename "$(readlink "$1/driver")" || echo -; }
if [ -d /sys/module/psl_vivian_pci ]; then STACK=psl; else STACK=stock; fi
VRB=psl_virtio_rpmsg_bus
[ -d /sys/module/psl_virtio_rpmsg_bus ] || VRB=virtio_rpmsg_bus
PDRV=$(drv_of "$D")
nrpmsg() { ls /sys/bus/rpmsg/devices 2>/dev/null | wc -l; }
# time offset of all absolute payload times (kernel option flt.tofs=S, used on the slower debug
# kernel together with scenario files shifted by the same amount)
TOFS=$(sed -n 's/.*flt\.tofs=\([0-9]*\).*/\1/p' /proc/cmdline); TOFS=${TOFS:-0}
# wait until /proc/uptime >= $1 + TOFS (seconds, integer)
wait_until() { while [ "$(upi)" -lt $(($1 + TOFS)) ]; do usleep 100000; done; }
sc() { timeout 15 /payload/bin/p3-simctl "$*" 2>&1; }
lqonline() {
	if [ "$STACK" = psl ]; then [ "$(cat $LQST 2>/dev/null)" = online ]; else [ -c /dev/lq ]; fi
}
stack_up() {
	[ -c /dev/literpc_ctrl0 ] && [ -c /dev/literpc0 ] && [ -c /dev/lq ] || return 1
	[ "$(nrpmsg)" -ge 5 ] || return 1
	if [ "$STACK" = psl ]; then
		grep -q '^ap_cnt=[1-9]' $DBG/psl_litequeue/info 2>/dev/null || return 1
	fi
	return 0
}
wait_up() { local w=0; while [ "$w" -lt $(($1 * 10)) ]; do stack_up && return 0; usleep 100000; w=$((w + 1)); done; return 1; }
stack_gone() { [ "$(nrpmsg)" = 0 ] && [ ! -e /dev/literpc_ctrl0 ] && [ ! -e /dev/lq ]; }
wait_gone() { local w=0; while [ "$w" -lt $(($1 * 10)) ]; do stack_gone && return 0; usleep 100000; w=$((w + 1)); done; return 1; }
showstate() {
	say "  t=$(up) endpoint driver=$(drv_of "$D") rpmsg=$(nrpmsg) dev=$(ls /dev | grep -E '^(literpc|lq$)' | tr '\n' ' ')"
	[ -e $DBG/psl_litequeue/info ] && say "  lqinfo: $(tr '\n' ' ' < $DBG/psl_litequeue/info)"
	[ -e $DBG/psl_vivian/info ] && say "  b1info: $(head -n1 $DBG/psl_vivian/info)"
	for f in $DBG/psl_vivian_mbox/*/stats $DBG/psl_vivian_mbox/stats; do [ -e "$f" ] && say "  mbox: $(tr '\n' ' ' < "$f" | cut -c1-400)"; done
	for f in $DBG/psl_vivian_virtio/*/stats; do [ -e "$f" ] && say "  virtio: $(tr '\n' ' ' < "$f" | cut -c1-300)"; done
	return 0
}
# functional check: stack up within $2 s (default 60), lookup, track-cmd, lq-info
fcheck() {
	local t=$1 to=${2:-60} o r
	if wait_up "$to"; then pass "$t: stack up (t=$(up))"
	else fail "$t: stack up within ${to}s"; showstate; return 1; fi
	o=$(timeout 30 copro-cli lookup brpc_tracking_svr 2>&1); r=$?
	check "$t: copro-cli lookup ($o)" '[ $r = 0 ] && echo "$o" | grep -q "addr 0x"'
	o=$(timeout 30 copro-cli track-cmd 0x0b 0 0 2>&1); r=$?
	check "$t: copro-cli track-cmd ($o)" '[ $r = 0 ] && echo "$o" | grep -q "op_res=0"'
	o=$(timeout 30 copro-cli lq-info TestQueue 2>&1); r=$?
	check "$t: copro-cli lq-info TestQueue ($o)" '[ $r = 0 ] && echo "$o" | grep -q "e_sz=64 e_cnt=8"'
	o=$(sc "echo fc-$t"); r=$?
	check "$t: sim_ctl echo ($o)" '[ $r = 0 ] && echo "$o" | grep -q "reply=fc-"'
}
unbind() { echo "$BDF" > /sys/bus/pci/drivers/$PDRV/unbind; }
bind() { echo "$BDF" > /sys/bus/pci/drivers/$PDRV/bind; }
# final reports (debug kernel: kmemleak / DMA-API / lockdep) + kernel log scan
KW='WARNING:|BUG:|KASAN|UBSAN|kmemleak: [0-9]+ new suspected|possible circular|inconsistent lock|possible recursive|DMA-API: .*(leak|wrong|failed|not mapped|free)|Oops|refcount_t|list_(add|del) corruption|ODEBUG|hung_task|blocked for more than|Unable to handle|Internal error|Call trace|use-after-free|soft lockup|rcu_.*stall'
reports() {
	if [ -e "$KML" ]; then
		echo scan > "$KML"; sleep 6; echo scan > "$KML"
		n=$(grep -c 'unreferenced object' "$KML")
		check "kmemleak: 0 unreferenced objects ($n)" '[ "$n" = 0 ]'
		[ "$n" = 0 ] || head -n 160 "$KML" | sed 's/^/flt:   kmemleak: /'
	fi
	if [ -e $DBG/dma-api/error_count ]; then
		n=$(cat $DBG/dma-api/error_count)
		check "DMA-API error_count 0 ($n)" '[ "$n" = 0 ]'
	fi
	if [ -e /proc/lockdep_stats ]; then
		n=$(sed -n 's/^ *debug_locks: *//p' /proc/lockdep_stats)
		check "lockdep debug_locks still 1 ($n)" '[ "$n" = 1 ]'
	fi
	dmesg > /tmp/dmesg.txt
	n=$(grep -cE "$KW" /tmp/dmesg.txt)
	say "kernel log problem lines: $n"
	grep -E "$KW" /tmp/dmesg.txt | head -n 60 | sed 's/^/flt:   dmesg: /'
	say "taint=$(cat /proc/sys/kernel/tainted)"
	say "RESULT pass=$NP fail=$NF"
}
start() {
	say "start payload=$1 tofs=$TOFS stack=$STACK pcidrv=$PDRV vrb=$VRB bdf=$BDF kernel=$(uname -r) t=$(up)"
	[ -e "$KML" ] && echo clear > "$KML"
	return 0
}
