#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
#
# Payload of drivers/test/b6/run-hdma.sh (configurations b, c, bd): dw-edma + psl_vivian_hdma
# on the booted clean-room stack, driven by psl_hdma_test (docs/b6-driver.md 1).
#   1. probe state: kernel log lines, dmaengine channels, interrupts, vector owners
#   2. engine check (model hook x-hdma-state through sim_ctl); without the engine only 1. runs
#   3. scenarios: stable lines (hdma-test: RESULT / SUMMARY, b6-hdma: CHECK) are collected and
#      printed at the end between "b6-hdma: BEGIN <phase>" and "b6-hdma: END <phase>"
#        common   transfers (the lines a stock-side test can reproduce) and model checksums
#        own      abort injection, life cycle (auxiliary unbind / bind, endpoint unbind / bind)
# /payload/params: LIFECYCLE=0|1.
. /payload/params
export PATH=/payload/bin:/bin:/sbin:/usr/bin
T=/sys/kernel/debug/psl_hdma_test
BDF=$(sed -n 's/.*[ ^]bringup.bdf=\([^ ]*\).*/\1/p' /proc/cmdline); BDF=${BDF:-0000:00:02.0}
RES=/tmp/common.txt
: > /tmp/common.txt; : > /tmp/own.txt; : > /tmp/info.txt
say() { echo "b6-hdma: $*"; }
up() { cut -d' ' -f1 /proc/uptime; }
sc() { timeout 15 p3-simctl "$*" 2>&1; }
hdev() { (cd /sys/bus/auxiliary/drivers/psl_vivian_hdma 2>/dev/null && ls -d psl_vivian.hdma.* 2>/dev/null | tr '\n' ' '); }
chans() { ls /sys/class/dma 2>/dev/null | tr '\n' ' '; }
emit() {	# phase file
	dmesg -n 1
	echo "b6-hdma: BEGIN $1"
	cat "$2"
	echo "b6-hdma: END $1"
	dmesg -n 8
}
run() {	# psl_hdma_test command
	echo "$*" > $T/run; rc=$?
	[ $rc = 0 ] || echo "b6-hdma: RUN-ERROR rc=$rc cmd=$*" >> $RES
	grep -E '^hdma-test: (RESULT|SUMMARY)' $T/result >> $RES
	grep '^hdma-test: INFO' $T/result >> /tmp/info.txt
}
crc_of() {	# dir: crc of the first RESULT of that direction in the last run
	sed -n "s/^hdma-test: RESULT .* dir=$1 .* crc=\(0x[0-9a-f]*\) .*/\1/p" $T/result | head -n1
}
vsum() {	# tag remote len expected-crc: the model's checksum of Vivian memory
	c=$(sc "x-hdma-sum $2 $3" | sed -n 's/.*crc=\(0x[0-9a-f]*\).*/\1/p')
	echo "b6-hdma: CHECK $1 vram remote=$2 len=$3 crc=${c:-none} $([ "$c" = "$4" ] && echo match || echo MISMATCH)" >> $RES
}

say "start uptime=$(up) params: $(tr '\n' ' ' < /payload/params)"
# ------------------------------------------------------------------ 1. probe state
dmesg | grep -E 'psl_vivian_hdma|psl_dw_edma|dw-edma|psl_hdma_test' | sed 's/^/b6-hdma: klog: /'
say "auxiliary device: $(hdev)"
say "dma channels: $(chans)"
sed 's/^/b6-hdma: dmaengine: /' /sys/kernel/debug/dmaengine/summary 2>/dev/null
grep -E 'dw-edma' /proc/interrupts | sed 's/  */ /g; s/^/b6-hdma: irq:/'
grep -E '^vector .* owner psl_vivian_hdma' /sys/kernel/debug/psl_vivian/info | sed 's/irq [0-9]* //; s/^/b6-hdma: /'
ls /sys/kernel/debug/dmaengine/ 2>/dev/null | tr '\n' ' ' | sed 's/^/b6-hdma: debugfs dmaengine: /'; echo
if [ -z "$(hdev)" ] || [ ! -e $T/run ]; then
	say "FAIL: glue not bound or test module missing"
	exit 1
fi
NCH=$(ls /sys/class/dma | wc -l)
echo "b6-hdma: CHECK probe channels=$NCH device=$(hdev | sed 's/ $//')" >> $RES

# ------------------------------------------------------------------ 2. engine
i=0
while [ $i -lt 120 ]; do
	sc "echo up" | grep -q 'reply=up' && break
	sleep 0.5; i=$((i + 1))
done
ST=$(sc "x-hdma-state")
say "sim_ctl after $i polls; x-hdma-state: $ST"
case "$ST" in
*"reply=ok"*) ;;
*)	say "engine: absent (model without the B6 HDMA engine): transfers skipped"
	emit common $RES
	say "done uptime=$(up)"
	exit 0 ;;
esac
say "engine: present"

# ------------------------------------------------------------------ 3. common scenarios
R0=0x210b00000
run h2d tag=h2-h2d-4k len=4096 seed=1
vsum h2-h2d-4k $R0 4096 "$(crc_of h2d)"
run d2h tag=h3-d2h-4k len=4096 seed=1
F=$(sc "x-hdma-fill 0x210c00000 4096 77" | sed -n 's/.*crc=\(0x[0-9a-f]*\).*/\1/p')
run d2h tag=h3-d2h-pre len=4096 remote=0x210c00000 seed=77
echo "b6-hdma: CHECK h3-d2h-pre model-fill crc=${F:-none} $([ "$F" = "$(crc_of d2h)" ] && echo match || echo MISMATCH)" >> $RES
run loop tag=h4-vmalloc-64k len=65536 buf=vmalloc seed=2
vsum h4-vmalloc-64k $R0 65536 "$(crc_of h2d)"
run loop tag=h5-multichunk len=89600 seg=64 seed=3
vsum h5-multichunk $R0 89600 "$(crc_of h2d)"
run loop tag=odd-1 len=1 seed=4
run loop tag=odd-4097 len=4097 buf=vmalloc seed=5
run loop tag=big-1m len=1048576 seed=6
vsum big-1m $R0 1048576 "$(crc_of h2d)"
run loop tag=rep-16 len=4096 count=16 seed=7
for n in 0 1 2; do run loop tag=chan-$n len=4096 chan=$n seed=8; done
run h2d tag=h6-prefill len=8192 jobs=2 seed=9
run mix tag=h6-bidir len=8192 jobs=2 seed=9
run h2d tag=h7-4jobs len=4096 jobs=4 count=4 seed=10
run d2h tag=h7-4jobs-rd len=4096 jobs=4 seed=13
say "common done uptime=$(up) state: $(sc 'x-hdma-state')"

# ------------------------------------------------------------------ 4. own
RES=/tmp/own.txt
say "abort rd0: $(sc 'x-hdma-abort 0 rd 1')"
run h2d tag=h8-abort-h2d len=4096 chan=0 seed=11
run loop tag=h8-after-h2d len=4096 chan=0 seed=12
say "abort wr1: $(sc 'x-hdma-abort 1 wr 1')"
run d2h tag=h8-abort-d2h len=4096 chan=1 seed=12
run loop tag=h8-after-d2h len=4096 chan=1 seed=14
if [ "$LIFECYCLE" = 1 ]; then
	D=/sys/bus/auxiliary/drivers/psl_vivian_hdma
	A=$(hdev | cut -d' ' -f1)
	echo "$A" > $D/unbind; say "unbind $A rc=$? left: '$(hdev)' channels: '$(chans)'"
	echo "b6-hdma: CHECK lc-aux-unbind channels=$(ls /sys/class/dma | wc -l)" >> $RES
	echo "$A" > $D/bind; say "bind $A rc=$? now: '$(hdev)' channels: '$(chans)'"
	echo "b6-hdma: CHECK lc-aux-bind channels=$(ls /sys/class/dma | wc -l)" >> $RES
	run loop tag=lc-aux-rebind len=8192 jobs=3 seed=20

	P=/sys/bus/pci/drivers/psl_vivian_pci
	echo "$BDF" > $P/unbind; say "unbind $BDF rc=$? left: '$(hdev)' channels: '$(chans)'"
	echo "b6-hdma: CHECK lc-pci-unbind channels=$(ls /sys/class/dma | wc -l)" >> $RES
	echo "$BDF" > $P/bind; say "bind $BDF rc=$?"
	i=0
	while [ $i -lt 100 ] && [ -z "$(hdev)" ]; do sleep 0.05; i=$((i + 1)); done
	say "hdma devices after $i polls: '$(hdev)' channels: '$(chans)' uptime=$(up)"
	echo "b6-hdma: CHECK lc-pci-bind channels=$(ls /sys/class/dma | wc -l)" >> $RES
	run loop tag=lc-pci-rebind len=8192 jobs=3 seed=21
	run loop tag=lc-pci-rebind-chunks len=89600 seg=64 seed=22
fi
say "own done uptime=$(up)"
grep -E 'dw-edma' /proc/interrupts | sed 's/  */ /g; s/^/b6-hdma: irq:/'

K=/sys/kernel/debug/kmemleak
if [ -e $K ]; then	# debug kernel: two scans, then the report (empty = no leak)
	echo scan > $K; sleep 6; echo scan > $K
	say "kmemleak report: $(wc -l < $K) lines"
	head -n 60 $K
fi
dmesg -n 1
echo "b6-hdma: BEGIN info"; cat /tmp/info.txt; echo "b6-hdma: END info"
dmesg -n 8
emit common /tmp/common.txt
emit own /tmp/own.txt
say "done uptime=$(up)"
