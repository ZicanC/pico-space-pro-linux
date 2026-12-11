#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
# P3 fix payload "lr18full" (key: fix): abi-tests --disruptive restricted by the kernel option
# flt.only=<list> (default lr), with psl_literpc dynamic debug, to find why lr18 fails after
# lr16 on the debug kernel in the full abi-disruptive run.
. /payload/lib.sh
start lr18full
ONLY=$(sed -n 's/.*flt\.only=\([^ ]*\).*/\1/p' /proc/cmdline); ONLY=${ONLY:-lr}
wait_up 120 || true
abi-tests --wait 60 --no-traps --disruptive --only "$ONLY" > /tmp/abi.tap 2>&1
grep -E "^(ok|not ok)|FAIL" /tmp/abi.tap | sed 's/^/flt:   abi: /'
dmesg | grep -E "psl_literpc|literpc" | tail -n 80 | sed 's/^/flt:   dmesg: /'
reports
