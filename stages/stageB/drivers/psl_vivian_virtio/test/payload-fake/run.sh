#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
#
# Payload of drivers/psl_vivian_virtio/test/run-fake.sh (TEST ONLY): exercises
# psl_vivian_virtio + the rpmsg bus driver against the psl_vvfake remote.
# /init has loaded rpmsg_ns, psl_vvfake and psl_vivian_virtio; the rpmsg bus
# driver (psl_virtio_rpmsg_bus.ko on mainline, the stock signed
# virtio_rpmsg_bus.ko on stock) and a second copy of psl_vivian_virtio.ko are
# in /payload and loaded here. Every check prints "VVTEST: PASS|FAIL ...";
# the last line is "VVTEST-RESULT: PASS|FAIL".
P=/payload
D=/sys/kernel/debug
grep -q " $D debugfs" /proc/mounts || mount -t debugfs debugfs $D
F=$D/psl_vvfake
VS=$D/psl_vivian_virtio/psl_vivian.virtio.0/stats
VRB_KO=$(ls $P/*rpmsg_bus.ko | head -n1)
VRB_MOD=$(basename "$VRB_KO" .ko)
pass=0
fail=0

ok() { pass=$((pass + 1)); echo "VVTEST: PASS $*"; }
ko() { fail=$((fail + 1)); echo "VVTEST: FAIL $*"; }
cmd() { echo "$*" > $F/cmd; }
vs() { sed -n "s/^$1: //p" $VS 2>/dev/null; }
fs() { sed -n "s/^$1: //p" $F/state; }
nrpmsg() { ls /sys/bus/rpmsg/devices 2>/dev/null | wc -l; }
nvirtio() { ls /sys/bus/virtio/devices 2>/dev/null | wc -l; }
# waitfor SECONDS 'shell condition'
waitfor() {
	_t=0
	while [ "$_t" -lt $(($1 * 10)) ]; do
		eval "$2" && return 0
		sleep 0.1
		_t=$((_t + 1))
	done
	return 1
}
# expect NAME 'shell condition'
expect() { if eval "$2"; then ok "$1"; else ko "$1 [$2]"; fi; }
echo_test() {  # echo_test SIZE COUNT [ERRNO]
	if out=$($P/rpmsg_echo /dev/rpmsg0 "$@"); then ok "$out"; else ko "echo $*: $out"; fi
}
up_wait() {  # up_wait LABEL: channels + /dev/rpmsg0 after a 0xa55
	if waitfor 15 '[ "$(nrpmsg)" = 6 ] && [ -c /dev/rpmsg0 ]'; then
		ok "$1: 5 channels + rpmsg_ctrl, /dev/rpmsg0"
	else
		ko "$1: rpmsg devices '$(ls /sys/bus/rpmsg/devices | tr '\n' ' ')'"
	fi
}
down_wait() {  # down_wait: the old /dev/rpmsg0 is gone (resident mdev removes it)
	waitfor 10 '[ ! -e /dev/rpmsg0 ] && [ "$(nrpmsg)" = 0 ]'
}

echo "vvtest: bus driver $VRB_MOD, kernel $(uname -r)"
nv0=$(nvirtio)

echo "== T0 probe"
expect "aux device bound, stats present" '[ -r "$VS" ]'
expect "waiting for 0xa55" '[ "$(vs state)" = wait-a55 ]'
expect "target reported" '[ -n "$(vs target)" ]'
echo "vvtest: target $(vs target), bus $(vs bus_module), buf $(vs buf_size)"

echo "== T1 invalid tables are rejected, no panic, the driver keeps waiting"
n=0
for c in "set 8 a" "set 8 9" "set 8 ffffffff" "set 0 0" "set 20 7" "set 20 1" "set 20 0" \
	 "set 28 1" "set 2c 3" "set 174 3" "set 174 400" "set 178 2" "set 178 18"; do
	cmd publish
	cmd "$c"
	cmd a55
	n=$((n + 1))
	if waitfor 5 '[ "$(vs rsc_errors)" = "$n" ]'; then
		ok "table '$c' rejected: $(vs last_rsc_error)"
	else
		ko "table '$c' not rejected (rsc_errors $(vs rsc_errors), state $(vs state))"
	fi
done
expect "still waiting after bad tables" '[ "$(vs state)" = wait-a55 ]'
expect "no virtio device registered" '[ "$(nvirtio)" = "$nv0" ]'
expect "remote untouched (status 0)" '[ "$(fs status)" = 0 ]'

echo "== T2 fixed table, rpmsg bus driver not loaded yet (late-load path)"
cmd publish
cmd a55
if waitfor 5 '[ "$(vs state)" = ready ]'; then ok "virtio device registered"; else ko "state $(vs state)"; fi
expect "one virtio device" '[ "$(nvirtio)" = $((nv0 + 1)) ]'
expect "status 1 (reset + ACK) without a bus driver" '[ "$(fs status)" = 1 ]'
expect "no rpmsg devices before the bus driver" '[ "$(nrpmsg)" = 0 ]'
insmod "$VRB_KO" && ok "insmod $VRB_MOD" || ko "insmod $VRB_MOD"
up_wait "late bus driver"
ls /sys/bus/rpmsg/devices | sed 's/^/vvtest: rpmsg device /'
for nm in rpmsg-tty-channel brpc_server brpc_client rpmsg_chrdev:A55 rpmsg-raw rpmsg_ctrl; do
	expect "channel $nm" 'ls /sys/bus/rpmsg/devices | grep -q "\.$nm\."'
done
expect "status 7 (DRIVER_OK)" '[ "$(fs status)" = 7 ]'
expect "remote activated once" '[ "$(fs active)" = 1 ] && [ "$(fs activations)" = 1 ]'
expect "vring0 num/align 0x200/0x10 written" '[ "$(fs vring0_num_align)" = "0x200 0x10" ]'
expect "vring1 num/align 0x200/0x10 written" '[ "$(fs vring1_num_align)" = "0x200 0x10" ]'
expect "vring DMA addresses written" '[ "$(fs vring0)" != 0x0 ] && [ "$(fs vring1)" != 0x0 ] && [ "$(fs vring0)" != "$(fs vring1)" ]'
expect "bufs_len 0x80000 (512 x 1024)" '[ "$(fs bufs_len)" = 0x80000 ]'
expect "bufs_dma written" '[ "$(fs bufs_dma)" != 0x0 ]'
expect "geometry consistent" '[ "$(fs geom_err)" = 0 ] && [ "$(fs incomplete)" = 0 ]'
expect "vq notifications enabled" '[ "$(vs notify_enabled)" = 1 ]'
expect "vring DMA = transport rings" '[ $(($(vs vring0))) = $(($(fs vring0))) ] && [ $(($(vs vring1))) = $(($(fs vring1))) ]'
expect "first kick (vq0 buffers) reached the remote" '[ "$(fs kicks_vq0)" -ge 1 ]'

echo "== T3 rpmsg round trips through rpmsg_char (rpmsg-raw 0x420 <-> 0x421)"
echo_test 16 4
echo_test 1000 4
echo_test 1008 2
echo_test 1009 1 90
echo_test 64 300
expect "every vq1 descriptor inside [bufs_dma, +bufs_len)" '[ "$(fs addr_err)" = 0 ] && [ "$(fs len_err)" = 0 ] && [ "$(fs flag_err)" = 0 ] && [ "$(fs head_err)" = 0 ]'
expect "remote received and echoed" '[ "$(fs echo)" -ge 310 ] && [ "$(fs v2a_sent)" = "$(fs echo)" ]'
expect "no kick errors" '[ "$(vs kick_errors)" = 0 ] && [ "$(vs txdone_errors)" = 0 ]'

echo "== T4 repeated 0xa55 and unexpected words are ignored"
a=$(vs a55_ignored)
cmd a55
if waitfor 5 '[ "$(vs a55_ignored)" = $((a + 1)) ]'; then ok "repeated 0xa55 ignored"; else ko "a55_ignored $(vs a55_ignored)"; fi
cmd "word 1234"
if waitfor 5 '[ "$(vs notify_bad)" -ge 1 ]'; then ok "word 0x1234 ignored"; else ko "notify_bad $(vs notify_bad)"; fi
expect "still one remote activation" '[ "$(fs activations)" = 1 ]'
echo_test 32 2

echo "== T5 rpmsg bus driver unload / reload"
rmmod "$VRB_MOD" && ok "rmmod $VRB_MOD" || ko "rmmod $VRB_MOD"
if down_wait; then ok "channels gone with the bus driver"; else ko "rpmsg devices left: $(nrpmsg)"; fi
expect "status 1 after unbind (reset, ACK)" '[ "$(fs status)" = 1 ]'
insmod "$VRB_KO" && ok "insmod $VRB_MOD again" || ko "insmod $VRB_MOD again"
up_wait "bus driver reloaded"
echo_test 200 3

echo "== T6 stalled link: status writes refused during teardown"
cmd "stall 1"
cmd aux-del
expect "status still 7 after a stalled teardown" '[ "$(fs status)" = 7 ]'
cmd "stall 0"
down_wait
cmd publish
cmd aux-add
cmd a55
up_wait "after stall"
echo_test 48 2

echo "== T7 20 link cycles (aux-del, publish, aux-add, 0xa55, echo)"
i=1
while [ $i -le 20 ]; do
	cmd aux-del
	down_wait || { ko "cycle $i: old devices not removed"; break; }
	cmd publish
	cmd aux-add
	cmd a55
	waitfor 15 '[ "$(nrpmsg)" = 6 ] && [ -c /dev/rpmsg0 ]' || { ko "cycle $i: channels"; break; }
	$P/rpmsg_echo /dev/rpmsg0 100 2 > /dev/null || { ko "cycle $i: echo"; break; }
	i=$((i + 1))
done
[ $i -gt 20 ] && ok "20 link cycles with echo"
expect "remote errors still 0" '[ "$(fs addr_err)" = 0 ] && [ "$(fs len_err)" = 0 ] && [ "$(fs geom_err)" = 0 ]'

echo "== T8 0xa55 sent before the transport binds (replayed at bind)"
rmmod psl_vivian_virtio && ok "rmmod psl_vivian_virtio" || ko "rmmod psl_vivian_virtio"
down_wait
d0=$(fs rx_delivered)
cmd publish
cmd a55
sleep 1
expect "0xa55 held by the controller while unbound" '[ "$(fs rx_delivered)" = "$d0" ] && [ ! -e "$VS" ]'
insmod $P/psl_vivian_virtio.ko && ok "insmod psl_vivian_virtio" || ko "insmod psl_vivian_virtio"
up_wait "early 0xa55"
echo_test 500 2

echo "== T9 unload everything"
rmmod psl_vivian_virtio && ok "rmmod psl_vivian_virtio" || ko "rmmod psl_vivian_virtio"
rmmod "$VRB_MOD" && ok "rmmod $VRB_MOD" || ko "rmmod $VRB_MOD"
rmmod psl_vvfake && ok "rmmod psl_vvfake" || ko "rmmod psl_vvfake"

echo "== kernel log check"
if [ -w $D/kmemleak ]; then
	echo scan > $D/kmemleak
	sleep 1
	echo scan > $D/kmemleak
	nleak=$(grep -c '^unreferenced object' $D/kmemleak)
	echo "vvtest: kmemleak: $nleak unreferenced object(s) (informational)"
	grep -A12 '^unreferenced object' $D/kmemleak | grep -E 'psl_|rpmsg|virtio|vring' | head -20 | sed 's/^/vvtest: kmemleak: /'
fi
bad=$(dmesg | grep -E 'WARNING:|BUG:|Oops|KASAN|DMA-API|UBSAN|possible circular|possible recursive|INFO: task|refcount_t|Unable to handle' |
	grep -vE 'DMA-API: (preallocated [0-9]+ debug entries|debugging enabled by kernel config)' | head -20)
if [ -z "$bad" ]; then ok "kernel log clean"; else ko "kernel log:"; echo "$bad" | sed 's/^/vvtest: dmesg: /'; fi
dmesg | grep -E 'psl_vivian|psl_vvfake|rpmsg|virtio' | tail -40 | sed 's/^/vvtest: log: /'

echo "VVTEST-RESULT: $([ $fail = 0 ] && echo PASS || echo FAIL) ($pass passed, $fail failed)"
