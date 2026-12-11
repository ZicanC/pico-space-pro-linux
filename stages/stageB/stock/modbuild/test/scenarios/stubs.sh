# SPDX-License-Identifier: GPL-2.0
# Scenario "stubs": the REAL stock copro modules on the stock kernel, with the two out-of-tree
# stub providers (psl_ipc_logging_stub, psl_msm_pcie_stub) in place of qcom_ipc_logging and
# pci-msm-drv.  No DT node / PCI device: the drivers register but do not probe (expected).
echo "== load (order of the stock dependency graph)"
for m in bd_event trace_console hmd_pm copro_pm psl_ipc_logging_stub psl_msm_pcie_stub \
	copro_pcie copro_liteipc rpmsg_ns virtio_rpmsg_bus copro_virtio copro_literpc copro_litequeue; do
	load $m.ko
done
echo "== /proc/modules"
cat /proc/modules
echo "== per-module taint (O = out-of-tree/unsigned vendor, empty = signed GKI)"
for d in /sys/module/*/taint; do m=${d%/taint}; m=${m##*/}; [ -f /sys/module/$m/refcnt ] || continue; echo "$m taint=$(cat $d) refcnt=$(cat /sys/module/$m/refcnt) holders=$(ls /sys/module/$m/holders | tr '\n' ',')"; done
echo "== drivers registered by the copro modules (bus/driver <- module)"
for d in /sys/bus/*/drivers/*; do
	[ -L "$d/module" ] || continue
	m=$(basename "$(readlink "$d/module")")
	case "$m" in copro*|hmd_pm|bd_event|trace_console|psl_*|virtio_rpmsg_bus|rpmsg_ns) echo "${d#/sys/bus/} <- $m" ;; esac
done
echo "== stub state"
cat /sys/kernel/debug/psl_msm_pcie_stub/registrations
echo "(registrations listed above; empty = copro_pcie did not probe, no PCI device)"
echo 1 > /sys/kernel/debug/psl_msm_pcie_stub/inject_event
grep -E "^copro_pcie|^psl_" /proc/modules | cut -d' ' -f1,3,4
echo "== unload in reverse order"
for m in copro_litequeue copro_literpc copro_virtio virtio_rpmsg_bus rpmsg_ns copro_liteipc copro_pcie \
	psl_msm_pcie_stub psl_ipc_logging_stub copro_pm hmd_pm trace_console bd_event; do
	unload $m
done
echo "== left: $(cut -d' ' -f1 /proc/modules | tr '\n' ' ')"
