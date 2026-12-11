#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
# P3 fix payload "lr18trace" (key: fix): the full abi-tests --disruptive run (as abi-disruptive)
# with the syscall-exit tracepoints of openat/ioctl filtered to errors, to get the errno of the
# lr18 create/open failure seen on the debug kernel.
. /payload/lib.sh
start lr18trace
T=/sys/kernel/tracing; [ -d $T/events ] || mount -t tracefs nodev $T 2>/dev/null
for e in sys_exit_openat sys_exit_ioctl; do
	if [ -d $T/events/syscalls/$e ]; then echo 'ret < 0' > $T/events/syscalls/$e/filter; echo 1 > $T/events/syscalls/$e/enable; fi
done
for e in sys_enter_openat sys_enter_ioctl; do [ -d $T/events/syscalls/$e ] && echo 1 > $T/events/syscalls/$e/enable; done
echo 1 > $T/tracing_on 2>/dev/null
say "tracing: $(ls $T/events/syscalls 2>/dev/null | grep -c exit) exit events"
/payload/bin/abi-tests --wait 30 --no-traps --disruptive > /tmp/abi.tap 2>&1
echo 0 > $T/tracing_on 2>/dev/null
grep -E "^not ok|FAIL" /tmp/abi.tap | sed 's/^/flt:   abi: /'
grep -E "abi-tests" $T/trace 2>/dev/null | grep -B2 "sys_exit_.*0xffff\|-> 0xf" | tail -n 60 | sed 's/^/flt:   tr: /'
grep -cE "abi-tests" $T/trace 2>/dev/null | sed 's/^/flt:   tracelines: /'
reports
