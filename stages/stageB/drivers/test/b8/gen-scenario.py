#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""gen-scenario.py T0_MS PERIOD_MS COUNT CNT_PERIOD_NS V0 VSTEP MCU0

Model scenario file for drivers/test/b8/run-tsync.sh: one time sync message per pulse,
injected with the raw x-ipc-v2a hook at the pulse's virtual time (docs/b8-timesync-spec.md
1.8, 5.6). The same formulas are in userspace/tsync-tests/tsync-abi.c (pulse_get).
"""
import sys


def main():
    t0, period, count, p, v0, vstep, mcu0 = map(int, sys.argv[1:8])
    for k in range(count):
        t = t0 + k * period
        q = (t * 1000000 // p) * 625 // 12
        vts, mcu = q + v0 + vstep * k, mcu0 + k
        print(f"{t} x-ipc-v2a 5 0x30530705 {k} {vts & 0xffffffff:#x} {vts >> 32:#x} "
              f"{mcu & 0xffffffff:#x} {mcu >> 32 & 0xffffffff:#x}")


main()
