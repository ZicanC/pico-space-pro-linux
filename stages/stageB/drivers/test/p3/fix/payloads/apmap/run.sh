#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
# P3 fix payload "apmap" (key: fix, finding A2): an AP-queue mapping held across a PCI remove +
# rescan. The 16 MiB AP buffer stays valid for the mapping (no SIGBUS); when the mapping goes,
# the buffer must return to the pool it came from (on (c) the 32 MiB DT reserved
# copro_mem_region, through the old device's DMA context), not to the buddy allocator. Checks:
#  - while the old buffer is held, the new binding may have no AP instance (on (c) the pool
#    cannot hold two 16 MiB buffers): reported, not a failure;
#  - after the munmap the new binding creates its AP instance (B5 retries when the held buffer
#    is freed) - only possible on (c) if the buffer really went back to the pool;
#  - a second remove + rescan gets an AP instance again; no Bad page / BUG / WARNING.
# Clean-room stacks (b, c) only (psl_litequeue debugfs).
. /payload/lib.sh
start apmap
LQI=$DBG/psl_litequeue/info
apdma() { sed -n 's/^ap_dma=//p' $LQI 2>/dev/null; }
fcheck initial 60
a0=$(apdma); say "ap_dma at boot: $a0"
o=$(sc "ap-queue FixApQ 64 8"); say "ap-queue FixApQ: $o"
ft apmap FixApQ 20 > /tmp/apmap.out 2>&1 &
pid=$!
usleep 2000000
say "$(head -n1 /tmp/apmap.out)"
echo 1 > $D/remove; wait_gone 20 && say "removed (mapping held)"
echo 1 > /sys/bus/pci/rescan
w=0; while [ $w -lt 300 ] && ! [ -c /dev/lq ]; do usleep 100000; w=$((w + 1)); done
usleep 3000000
say "rescan 1 (mapping held): $(tr '\n' ' ' < $LQI | cut -c1-200)"
wait $pid
say "$(tail -n1 /tmp/apmap.out)"
check "mapping survived the remove and was unmapped without SIGBUS" 'grep -q "sigbus=0.*munmap=0" /tmp/apmap.out'
fcheck "after the munmap (AP instance of the new binding)" 60
a1=$(apdma); say "ap_dma after the munmap: $a1"
check "AP instance exists after the old buffer was released ($a1)" '[ -n "$a1" ] && [ "$a1" != none ]'
usleep 500000
echo 1 > $D/remove; wait_gone 20 && say "removed again"
echo 1 > /sys/bus/pci/rescan
fcheck "rescan 2" 60
a2=$(apdma); say "ap_dma after rescan 2: $a2"
check "AP instance exists after the second rescan ($a2)" '[ -n "$a2" ] && [ "$a2" != none ]'
n=$(dmesg | grep -cE 'Bad page|bad_page|BUG:|WARNING:|cma: .*fail')
check "no Bad page / BUG / WARNING / cma failure in the kernel log ($n)" '[ "$n" = 0 ]'
reports
