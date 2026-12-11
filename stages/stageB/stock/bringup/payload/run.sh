#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
#
# Default payload of stock/bringup/run-{stock,mainline}.sh: endpoint state at the start, then
# for bringup.wait guest seconds (kernel command line, default 20) one line per second-granular
# event (device node appeared/disappeared in /dev - created by the resident "mdev -d" of /init -,
# stock LiteQueue debugfs state change), then a final state dump.  The endpoint BDF comes from
# bringup.bdf (default 0000:00:02.0).  All lines start with "bringup: " or are tool output.
arg() { sed -n "s/.*[ ^]$1=\([^ ]*\).*/\1/p" /proc/cmdline | tail -n1; }
W=$(arg bringup.wait); W=${W:-20}
BDF=$(arg bringup.bdf); BDF=${BDF:-0000:00:02.0}
D=/sys/bus/pci/devices/$BDF
say() { echo "bringup: $*"; }
up() { cut -d' ' -f1 /proc/uptime; }

endpoint() {
	if [ -e "$D/vendor" ]; then
		drv=-; [ -L "$D/driver" ] && drv=$(basename "$(readlink "$D/driver")")
		say "endpoint $BDF id=$(cat "$D/vendor"):$(cat "$D/device") class=$(cat "$D/class") driver=$drv msi_irqs=$(ls "$D/msi_irqs" 2>/dev/null | wc -l) of_node=$(cat "$D/of_node/name" 2>/dev/null || echo -)"
	else
		say "endpoint $BDF not present"
	fi
}

say "start uptime=$(up) wait=${W}s bdf=$BDF randomize_va_space=$(cat /proc/sys/kernel/randomize_va_space)"
endpoint
psl-pci "$BDF"

ls /dev | sort > /tmp/bringup-dev.0
lqlast=$(cat /sys/kernel/debug/copro_litequeue/state 2>/dev/null)
say "litequeue state '${lqlast:-n/a}' at uptime=$(up)"
i=0
while [ "$i" -lt "$W" ]; do
	sleep 1
	i=$((i + 1))
	ls /dev | sort > /tmp/bringup-dev.1
	for n in $(grep -vxF -f /tmp/bringup-dev.0 /tmp/bringup-dev.1); do say "devnode /dev/$n present at uptime=$(up) (t+${i}s)"; done
	for n in $(grep -vxF -f /tmp/bringup-dev.1 /tmp/bringup-dev.0); do say "devnode /dev/$n removed at uptime=$(up) (t+${i}s)"; done
	mv /tmp/bringup-dev.1 /tmp/bringup-dev.0
	lq=$(cat /sys/kernel/debug/copro_litequeue/state 2>/dev/null)
	if [ "$lq" != "$lqlast" ]; then say "litequeue state '$lq' at uptime=$(up) (t+${i}s)"; lqlast=$lq; fi
done

say "final uptime=$(up)"
endpoint
ls "$D/msi_irqs" 2>/dev/null | tr '\n' ' '; echo
grep -E "ITS-PCI-MSI-$BDF|lite|rsc|a55|copro|hmd|psl" /proc/interrupts
psl-pci "$BDF"
say "rpmsg devices: $(ls /sys/bus/rpmsg/devices 2>/dev/null | tr '\n' ' ')"
say "auxiliary devices: $(ls /sys/bus/auxiliary/devices 2>/dev/null | tr '\n' ' ')"
for n in lq literpc_ctrl0 rpmsg_ctrl0; do [ -e "/dev/$n" ] && ls -l "/dev/$n"; done
ls /sys/kernel/debug/copro_litequeue/ 2>/dev/null | tr '\n' ' '; echo
cat /sys/kernel/debug/copro_litequeue/copro_table 2>/dev/null | head -5
cat /sys/kernel/debug/psl_msm_pcie_stub/registrations 2>/dev/null
grep -i -E 'cma' /proc/meminfo
say "done"
