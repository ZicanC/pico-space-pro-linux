#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
# P3 fault payload "boot" (key: faults): faults injected from t=0 by the scenario file, so the
# first handshake of the boot is affected on every configuration (a, b, c) without unbind:
#   bootstall6     ipc-stall on at 0 s, off at 6 s   (ring info unacknowledged for ~4.7 s)
#   bootstall1800  ipc-stall on at 0 s, off at 1.8 s (tx-ack late but within the 1 s window?)
#   burst4         x-ipc-hs-burst 4 armed at 0 s (4 back-to-back requests at the first request)
#   reject         x-ipc-hs-reject on at 0 s (ring info rejected)
# Reports whether the stack comes up within 90 s, the handshake log lines, the device's view
# (x-ipc-state), and on the clean-room stack whether a rebind recovers.
. /payload/lib.sh
start boot
if wait_up 90; then up1=1; pass "B stack up without intervention (t=$(up))"; else up1=0; fail "B stack up within 90 s without intervention"; fi
showstate
dmesg | grep -iE "handshake|liteipc|lite_ipc|ipc_|mbox|LiteQueue|litequeue|virtio|copro_pci|0xa55|a55" | grep -v "psl-init" | head -n 40 | sed 's/^/flt:   boot dmesg: /'
if [ $up1 = 1 ]; then fcheck boot 5; say "B device: $(sc x-ipc-state)"; fi
if [ $up1 = 0 ] && [ "$STACK" = psl ]; then
	unbind; wait_gone 10; bind
	fcheck "B recovery by rebind" 40
	say "B device: $(sc x-ipc-state)"
fi
reports
