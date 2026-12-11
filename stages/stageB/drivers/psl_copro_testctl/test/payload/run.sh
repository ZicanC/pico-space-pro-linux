#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
# Payload of drivers/psl_copro_testctl/test/run-knobs.sh: the difftest step-15 knobs.
up() { cut -d' ' -f1 /proc/uptime; }
echo "knobs: start uptime=$(up) modules: $(cut -d' ' -f1 /proc/modules | tr '\n' ' ')"
ls -l /sys/kernel/debug/psl_copro_testctl /sys/kernel/debug/copro_litequeue 2>&1 | sed 's/^/knobs: dbg: /'
/payload/bin/knob_test 200
echo "knobs: knob_test rc=$? uptime=$(up)"
dmesg | grep -E 'testctl|litequeue|LiteQueue|lq |stall' | tail -40
echo "knobs: done uptime=$(up)"
