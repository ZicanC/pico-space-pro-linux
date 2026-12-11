#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
# P3 fix payload "lr18rep" (key: fix): abi-tests lr01..lr16 (--disruptive) as in the matrix run,
# then immediately an lr18-like CREATE + open with every errno (ft eptstep).
. /payload/lib.sh
start lr18rep
/payload/bin/abi-tests --wait 30 --no-traps --disruptive --only lr01,lr02,lr03,lr04,lr05,lr06,lr07,lr08,lr09,lr10,lr11,lr12,lr13,lr14,lr15,lr16 > /tmp/abi.tap 2>&1
ft eptstep fixlr18 > /tmp/ep.out 2>&1
ft eptstep fixlr18b > /tmp/ep2.out 2>&1
grep -E "^(ok|not ok)|FAIL" /tmp/abi.tap | tail -n 3 | sed 's/^/flt:   abi: /'
sed 's/^/flt:   1st: /' /tmp/ep.out; sed 's/^/flt:   2nd: /' /tmp/ep2.out
dmesg | grep -E "psl_literpc|literpc|rpmsg|virtio" | tail -n 30 | sed 's/^/flt:   dmesg: /'
reports
