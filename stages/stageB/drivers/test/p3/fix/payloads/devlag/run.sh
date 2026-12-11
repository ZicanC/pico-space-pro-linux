#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
# P3 fix payload "devlag" (key: fix, open item O-1): /dev nodes are made by the resident
# "mdev -d" (no devtmpfs), i.e. asynchronously to sysfs. After a PCI remove/rescan, measure when
# /sys/class/literpc/literpc_ctrl0 + its name-service child appear in sysfs and when
# /dev/literpc_ctrl0 is a char node with the major:minor sysfs reports.
. /payload/lib.sh
start devlag
wait_up 120 || true
C=/sys/class/literpc/literpc_ctrl0
up() { cut -d' ' -f1 /proc/uptime; }
node() { ls -l "$1" 2>/dev/null | awk '{print $5 $6}' | tr -d ' ' | sed 's/,/:/'; }
for i in 1 2 3; do
	echo 1 > $D/remove; wait_gone 30
	old=$(node /dev/literpc_ctrl0); oldns=$(node /dev/literpc0)
	echo 1 > /sys/bus/pci/rescan; t0=$(up)
	ts=; tn=; td=; first=
	n=0
	while [ $n -lt 6000 ]; do
		if [ -z "$ts" ] && [ -e $C ]; then ts=$(up); first="dev at sysfs time: $(node /dev/literpc_ctrl0 || true) (sysfs dev $(cat $C/dev 2>/dev/null))"; fi
		if [ -n "$ts" ] && [ -z "$tn" ] && [ -e $C/literpc0 ]; then tn=$(up); first="$first; at ns time: /dev/literpc_ctrl0 $(node /dev/literpc_ctrl0 || echo -) /dev/literpc0 $(node /dev/literpc0 || echo -)"; fi
		if [ -n "$ts" ] && [ -z "$td" ] && [ "$(node /dev/literpc_ctrl0)" = "$(cat $C/dev 2>/dev/null)" ]; then td=$(up); fi
		[ -n "$ts" ] && [ -n "$tn" ] && [ -n "$td" ] && break
		usleep 5000; n=$((n + 1))
	done
	say "cycle $i: before rescan /dev/literpc_ctrl0=${old:--} /dev/literpc0=${oldns:--}; rescan t0=$t0 sysfs ctrl0 $ts, sysfs ns child $tn, /dev/literpc_ctrl0 matching $td"
	say "cycle $i: $first"
	usleep 3000000
done
tail -n 20 /run/psl/mdev.log 2>/dev/null | sed 's/^/flt:   mdev: /'
reports
