#!/bin/sh
# Experiment d payload: what the copro modules left behind after loading
# (drivers, classes, device nodes, parameters) with no Vivian PCI device present.
echo "== loaded copro-related modules"
grep -E '^(copro|time_sync|hmd_pm|bd_event|trace_console|pci_msm|pcie_pdc|virtio_rpmsg|rpmsg_ns|qcom_ipc_logging|minidump)' /proc/modules

echo "== drivers registered by them (bus/driver <- module, bound devices)"
for d in /sys/bus/*/drivers/*; do
	[ -L "$d/module" ] || continue
	m=$(basename "$(readlink "$d/module")")
	case "$m" in
	copro*|time_sync|hmd_pm|bd_event|trace_console|pci_msm_drv|pcie_pdc|virtio_rpmsg_bus|rpmsg_ns) ;;
	*) continue ;;
	esac
	bound=""
	for l in "$d"/*; do
		[ -L "$l" ] || continue
		case "${l##*/}" in module) continue ;; esac
		bound="$bound ${l##*/}"
	done
	echo "${d#/sys/bus/} <- $m bound:${bound:- none}"
done

echo "== module parameters"
for p in /sys/module/copro*/parameters/* /sys/module/pci_msm_drv/parameters/* /sys/module/time_sync/parameters/* /sys/module/trace_console/parameters/*; do
	[ -e "$p" ] || continue
	echo "$p = $(cat "$p" 2>&1 | head -1)"
done

echo "== /sys/class entries of interest"
for c in literpc lq copro rpmsg misc; do
	[ -d "/sys/class/$c" ] && echo "/sys/class/$c: $(ls "/sys/class/$c" | tr '\n' ' ')"
done

echo "== PCI: drivers and devices"
ls /sys/bus/pci/drivers
for d in /sys/bus/pci/devices/*; do
	echo "${d##*/} $(cat "$d/vendor"):$(cat "$d/device") driver=$( [ -L "$d/driver" ] && basename "$(readlink "$d/driver")" || echo - )"
done

echo "== debugfs entries created by the modules"
ls /sys/kernel/debug | grep -i -E 'copro|lite|ipc|lq|trace_console|bevent|pci-msm|hmd|vivian|time' 
exit 0
