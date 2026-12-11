#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
#
# Payload of scripts/b6-run.sh (stage B6, differential H12): ONE scenario list for the stock
# copro_hdma module (configuration a, test client stock/hdma-test/psl_copro_hdma_test) and for
# mainline dw-edma + psl_vivian_hdma (configurations b and c, test client drivers/psl_hdma_test).
# Both clients take the same commands in debugfs <client>/run and print the same result lines
# (docs/b6-driver.md 1.2, docs/b6-integration.md 2).
#
# /payload/params: NAME=<run name> SETTLE_MS=<ms>
#   xfer      transfers that must give the same user-visible result everywhere (H2 - H7, sizes,
#             channels); the Vivian side is checked through the model (x-hdma-sum / x-hdma-fill)
#   errors    injected abort, unreachable Vivian address, lost completion (H8, H9): the stock
#             module and dw-edma REPORT these differently (docs/b6-integration.md 4)
#   conc      H6 / H7 again with the completion delayed by the device (property hdma-delay-us),
#             so that the transfers really overlap
#   align     small and not page-aligned AP buffers (the stock mapping path differs here)
#   stock-pm  configuration a only: stall gate (H10), suspend / resume and link cycle (H11)
# Output: stable lines between "b6-h12: BEGIN results" and "b6-h12: END results" (hdma-test:
# RESULT / SUMMARY, b6-h12: CHECK); INFO lines between BEGIN info / END info (not compared).
# Every scenario is announced to the device model with a sim_ctl echo "b6:<tag>" (or
# "b6:~<tag>" when its transfers may run in any order): the comparison rule N20 of
# qemu/test/tnorm.py tags the transfer records with it.
. /payload/params
export PATH=/payload/bin:/bin:/sbin:/usr/bin
T=/sys/kernel/debug/psl_hdma_test
[ -e $T/run ] || T=/sys/kernel/debug/psl_copro_hdma_test
RES=/tmp/results.txt
INFO=/tmp/info.txt
: > $RES; : > $INFO
say() { echo "b6-h12: $*"; }
up() { cut -d' ' -f1 /proc/uptime; }
sc() { timeout 15 p3-simctl "$*" 2>&1; }
check() { echo "b6-h12: CHECK $*" >> $RES; }
mark() { sc "echo b6:$1" > /dev/null; }
run() {	# <op> key=value ... (tag= first)
	tag=${2#tag=}
	mark "${UNORD:+~}$tag"
	echo "$*" > $T/run; rc=$?
	[ $rc = 0 ] || echo "b6-h12: RUN-ERROR rc=$rc cmd=$*" >> $RES
	grep -E '^hdma-test: (RESULT|SUMMARY)' $T/result >> $RES
	grep '^hdma-test: INFO' $T/result >> $INFO
}
crc_of() {	# dir: crc of the first RESULT of that direction in the last run
	sed -n "s/^hdma-test: RESULT .* dir=$1 .* crc=\(0x[0-9a-f]*\) .*/\1/p" $T/result | head -n1
}
vsum() {	# tag remote len expected-crc: the model's checksum of Vivian memory
	c=$(sc "x-hdma-sum $2 $3" | sed -n 's/.*crc=\(0x[0-9a-f]*\).*/\1/p')
	check "$1 vram remote=$2 len=$3 crc=${c:-none} $([ "$c" = "$4" ] && echo match || echo MISMATCH)"
}
finish() {
	# N17 marker: everything after it (shutdown, driver removal, the state dump below) is cut
	# from the comparison. x-hdma-state reports per-channel counters; which channel a
	# concurrent job got is not part of the contract (N20 e), so it must not be compared.
	sc "echo __END__" > /dev/null
	say "x-hdma-state: $(sc 'x-hdma-state')"
	dmesg -n 1
	echo "b6-h12: BEGIN info"; cat $INFO; echo "b6-h12: END info"
	echo "b6-h12: BEGIN results"; cat $RES; echo "b6-h12: END results"
	dmesg -n 8
	say "$NAME: $(grep -c '^hdma-test: RESULT' $RES) result(s), $(grep -c ' status=ok ' $RES) ok, $(grep -cE 'MISMATCH|RUN-ERROR' $RES) bad check(s)"
	say "done uptime=$(up)"
	exit "${1:-0}"
}

say "start name=$NAME uptime=$(up) client=$T"
if [ ! -e $T/run ]; then
	say "FAIL: no test client ($T/run)"
	exit 1
fi
# the stock module comes up on the 'online' event of copro_pcie; ours at auxiliary probe
[ -e $T/state ] && say "copro_hdma_state=$(cat $T/state)"
say "dma channels: $(ls /sys/class/dma 2>/dev/null | tr '\n' ' ')"
grep -E 'dw-edma' /proc/interrupts | sed 's/  */ /g; s/^/b6-h12: irq:/'
check "probe channels=$(ls /sys/class/dma 2>/dev/null | wc -l)"
# sim_ctl needs the LiteRPC control device; then let the start-up traffic of the stack settle so
# that the first hook lands in the same protocol state on every configuration
psl-waitfor -q /dev/literpc_ctrl0 30
usleep "$((${SETTLE_MS:-1000} * 1000))"
ST=$(sc "x-hdma-state")
say "x-hdma-state: $ST"
case "$ST" in *"reply=ok"*) ;; *) say "FAIL: no HDMA engine in the device model"; exit 1 ;; esac

R0=0x210b00000
case "$NAME" in
xfer)
	run h2d tag=h2-h2d-4k len=4096 seed=1
	vsum h2-h2d-4k $R0 4096 "$(crc_of h2d)"
	run d2h tag=h3-d2h-4k len=4096 seed=1
	mark h3-prefill
	F=$(sc "x-hdma-fill 0x210c00000 4096 77" | sed -n 's/.*crc=\(0x[0-9a-f]*\).*/\1/p')
	run d2h tag=h3-d2h-pre len=4096 remote=0x210c00000 seed=77
	check "h3-d2h-pre model-fill crc=${F:-none} $([ "$F" = "$(crc_of d2h)" ] && echo match || echo MISMATCH)"
	run loop tag=h4-vmalloc-64k len=65536 buf=vmalloc seed=2
	vsum h4-vmalloc-64k $R0 65536 "$(crc_of h2d)"
	# 1400 pairwise non-adjacent pages: 1400 list elements > 1364 per list region = two chunks
	run loop tag=h5-multichunk len=5734400 buf=frag seed=3
	vsum h5-multichunk $R0 5734400 "$(crc_of h2d)"
	run loop tag=odd-1 len=1 buf=vmalloc seed=4
	run loop tag=odd-4097 len=4097 buf=vmalloc seed=5
	run loop tag=big-1m len=1048576 seed=6
	vsum big-1m $R0 1048576 "$(crc_of h2d)"
	run loop tag=rep-16 len=4096 count=16 seed=7
	for n in 0 1 2; do run loop tag=chan-$n len=4096 chan=$n seed=8; done
	UNORD=1
	run h2d tag=h6-prefill len=8192 jobs=2 seed=9
	run mix tag=h6-bidir len=8192 jobs=2 seed=9
	run h2d tag=h7-4jobs len=4096 jobs=4 count=4 seed=10
	run d2h tag=h7-4jobs-rd len=4096 jobs=4 seed=13
	UNORD=
	;;
conc)
	# the device completes every transfer hdma-delay-us after its doorbell (scripts/b6-run.sh)
	say "delay: $(sc 'x-hdma-delay')"
	UNORD=1
	run h2d tag=h6-prefill len=8192 jobs=2 seed=9
	run mix tag=h6-bidir len=8192 jobs=2 seed=9
	run h2d tag=h7-4jobs len=4096 jobs=4 count=4 seed=10
	run d2h tag=h7-4jobs-rd len=4096 jobs=4 seed=13
	run loop tag=h7-6jobs-loop len=16384 jobs=6 count=2 buf=vmalloc seed=30
	UNORD=
	;;
align)
	# A kmalloc buffer below a page is not page-aligned, and off=<n> moves the data further
	# into the allocation. Mainline dw-edma hands the scatterlist entry to the engine as it
	# is; what the stock AP-side mapping does with such a buffer is what this sweep answers
	# (docs/b6-integration.md section 4, finding F6). The Vivian side of every case is
	# checked against the model, so a transfer that moved the wrong bytes is visible even
	# when the API reports success.
	seed=50
	for len in 1 8 63 64 4096; do
		for off in 0 1 8 32 64; do
			seed=$((seed + 1))
			R=0x210b00000
			run loop tag=al-l$len-o$off len=$len off=$off seed=$seed
			vsum al-l$len-o$off $R $len "$(crc_of h2d)"
		done
	done
	run loop tag=al-vmalloc-64 len=64 buf=vmalloc seed=90
	vsum al-vmalloc-64 0x210b00000 64 "$(crc_of h2d)"
	;;
errors)
	mark inject-abort-rd0
	say "abort rd0: $(sc 'x-hdma-abort 0 rd 1')"
	run h2d tag=h8-abort-h2d len=4096 chan=0 seed=11
	run loop tag=h8-after-h2d len=4096 chan=0 seed=12
	mark inject-abort-wr1
	say "abort wr1: $(sc 'x-hdma-abort 1 wr 1')"
	run d2h tag=h8-abort-d2h len=4096 chan=1 seed=12
	run loop tag=h8-after-d2h len=4096 chan=1 seed=14
	# Vivian-side address outside every RAM region of the model: the engine completes
	run h2d tag=vmiss-h2d len=4096 remote=0x300000000 seed=15
	run loop tag=vmiss-after len=4096 seed=16
	# H9, last (it costs a channel on both stacks): the completion of the next transfer on read
	# channel 2 never arrives (10 min of virtual time)
	mark delay-on
	say "delay on: $(sc 'x-hdma-delay 600000000')"
	run h2d tag=h9-lost-irq len=4096 chan=2 seed=17
	mark delay-off
	say "delay off: $(sc 'x-hdma-delay 0')"
	run h2d tag=h9-after-same-chan len=4096 chan=2 seed=18
	run h2d tag=h9-after-other-chan len=4096 chan=0 seed=19
	run d2h tag=h9-after-other-dir len=4096 chan=0 seed=19
	;;
stock-pm)
	C=/sys/kernel/debug/psl_copro_testctl
	BDF=$(sed -n 's/.*[ ^]bringup.bdf=\([^ ]*\).*/\1/p' /proc/cmdline); BDF=${BDF:-0000:00:02.0}
	run loop tag=pm-before len=4096 seed=40
	# H10: stall gate
	mark stall-on
	echo 1 > $C/stall; check "stall-on rc=$? stall=$(cat $C/stall)"
	run h2d tag=h10-stalled len=4096 seed=41
	mark stall-off
	echo 0 > $C/stall; check "stall-off rc=$? stall=$(cat $C/stall)"
	run loop tag=h10-after len=4096 seed=42
	# H11a: suspend request from the co-processor side, resume by the next AP activity
	mark suspend
	say "suspend: $(sc 'suspend')"
	sleep 3
	say "power state: $(cat /sys/bus/pci/devices/$BDF/power_state 2>/dev/null) runtime: $(cat /sys/bus/pci/devices/$BDF/power/runtime_status 2>/dev/null)"
	run loop tag=h11-after-suspend len=4096 seed=43
	say "power state: $(cat /sys/bus/pci/devices/$BDF/power_state 2>/dev/null)"
	sleep 2
	run loop tag=h11-after-resume len=4096 seed=44
	# H11b: link cycle (PCI remove / rescan, the P3 way)
	mark link-cycle
	echo 1 > /sys/bus/pci/devices/$BDF/remove; say "remove rc=$?"
	sleep 1
	check "link-down copro_hdma_state=$(cat $T/state)"
	run h2d tag=h11-link-down len=4096 seed=45
	echo 1 > /sys/bus/pci/rescan; say "rescan rc=$?"
	i=0
	while [ $i -lt 100 ] && [ "$(cat $T/state)" != 1 ]; do usleep 100000; i=$((i + 1)); done
	say "hdma state 1 after $i polls"
	psl-waitfor -q /dev/literpc_ctrl0 30
	sleep 2
	check "link-up copro_hdma_state=$(cat $T/state)"
	run loop tag=h11-after-link-cycle len=4096 seed=46
	;;
*)
	say "FAIL: unknown run name '$NAME'"
	exit 1
	;;
esac
say "interrupts:"
grep -E 'dw-edma' /proc/interrupts | sed 's/  */ /g; s/^/b6-h12: irq:/'
dmesg | grep -a -i -e 'hdma' -e 'edma' -e 'copro_dma' -e 'stalled' | grep -a -v -e 'hdma-test: ' | tail -n 40 | sed 's/^/b6-h12: klog: /'
finish 0
