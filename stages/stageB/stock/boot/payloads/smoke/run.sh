#!/bin/sh
# Payload of the boot smoke test: facts about console, command line, CPU and
# the features the stock configuration asks for (KASAN hw-tags, pKVM, PSCI).
show() { echo "== $*"; "$@" 2>&1; }
show cat /proc/consoles
show cat /proc/bootconfig
show sed -n 1,10p /proc/cpuinfo
show head -3 /proc/meminfo
echo "== chosen/stdout-path: $(tr -d '\0' < /sys/firmware/devicetree/base/chosen/stdout-path)"
echo "== chosen/bootargs: $(tr -d '\0' < /sys/firmware/devicetree/base/chosen/bootargs)"
echo "== kernel messages of interest"
dmesg | grep -i -E 'kasan|KernelAddressSanitizer|mte|kvm|psci|bootconfig|earlycon|console \[|GIC|ITS|pci-host|root bus resource|Kernel command line|CPU features: detected: (Address auth|Memory Tagging|Branch Target)|EL[12]|trace_printk|taint|WARNING|BUG|Oops|cut here'
echo "== config.gz md5"
zcat /proc/config.gz | md5sum
echo "== uptime"; cat /proc/uptime

# Optional destructive actions for the termination tests (01-boot-matrix.sh):
#   smoke.action=crash   NULL dereference through sysrq (oops -> panic_on_oops)
for a in $(cat /proc/cmdline); do
	case "$a" in
	smoke.action=crash)
		echo "== smoke.action=crash: echo c > /proc/sysrq-trigger"
		echo c > /proc/sysrq-trigger
		;;
	esac
done
exit 0
