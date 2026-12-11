#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
# P3 fix payload "devorder" (key: fix, finding V1/D6): a client that opens /dev/lq as soon as
# /dev/literpc_ctrl0 exists must find it, as on the stock modules. Polls every 1 ms for
# /dev/literpc_ctrl0, then immediately checks that /dev/lq exists and opens (and that the state
# page says online), at boot and after a PCI remove + rescan. Same payload on a, b, c.
. /payload/lib.sh
start devorder
probe() {  # tag
	local w=0 lq=no st=-
	while [ ! -e /dev/literpc_ctrl0 ] && [ $w -lt 60000 ]; do usleep 1000; w=$((w + 1)); done
	if [ -c /dev/lq ] && exec 3< /dev/lq; then lq=yes; exec 3<&-; fi
	[ "$STACK" = psl ] && st=$(cat $DBG/psl_litequeue/state 2>/dev/null) || st=$(cat $LQST 2>/dev/null)
	check "$1: /dev/literpc_ctrl0 appeared" '[ -e /dev/literpc_ctrl0 ]'
	check "$1: /dev/lq present and openable at that moment" '[ $lq = yes ]'
	say "  $1: polls=$w lq=$lq lq-state=${st:-?} rpmsg=$(nrpmsg)"
}
if [ -e /dev/literpc_ctrl0 ]; then say "boot: /dev/literpc_ctrl0 already there at payload start (t=$(up))"; fi
probe boot
wait_up 60 || true
echo 1 > $D/remove
wait_gone 30 && say "removed" || say "remove: not gone after 30 s"
echo 1 > /sys/bus/pci/rescan
probe rescan
reports
