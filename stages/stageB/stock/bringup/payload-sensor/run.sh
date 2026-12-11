#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
#
# Payload of stock/bringup/b8-sensor-demo.sh (stage B8, configuration a): state of the stock
# sensor modules after loading, then userspace/sensor-tests/sensor-smoke (installed as
# /payload/bin/sensor-smoke), then the kernel messages of the sensor drivers.
# Kernel command line: psl.sns.args="..." replaces the sensor-smoke arguments ('+' = space).
arg() { sed -n "s/.*[ ^]$1=\([^ ]*\).*/\1/p" /proc/cmdline | tail -n1; }
say() { echo "b8-sensor: $*"; }
A=$(arg psl.sns.args | tr + ' '); A=${A:---wait 60 --probe-unaligned}

say "start uptime=$(cut -d' ' -f1 /proc/uptime) cpus=$(grep -c ^processor /proc/cpuinfo)"
for m in copro_common copro_sensor copro_als; do
	[ -d /sys/module/$m ] && say "module $m loaded" || say "module $m NOT loaded"
done
for d in bytedance_copro_sensor bytedance_copro_als; do
	say "platform driver $d: $(ls /sys/bus/platform/drivers/$d 2>/dev/null | grep -v -e bind -e uevent | tr '\n' ' ')"
done
for n in copro_sensor copro_ctrl copro_tracker copro_als; do
	psl-waitfor /dev/$n 5 > /dev/null 2>&1
	[ -c /dev/$n ] && say "devnode /dev/$n $(cat /sys/class/misc/$n/dev 2>/dev/null)" || say "devnode /dev/$n missing"
done
dmesg | grep -c . > /tmp/b8-dmesg.0

say "run: sensor-smoke $A"
# shellcheck disable=SC2086
/payload/bin/sensor-smoke $A
say "sensor-smoke exit=$?"

say "kernel messages of the sensor drivers:"
dmesg | grep -a -e COPRO_SENSOR -e COPRO_ALS -e '\[CSR\]' -e fortify -e 'Unable to handle' -e 'alignment' | tail -n 60
say "done uptime=$(cut -d' ' -f1 /proc/uptime)"
exit 0
