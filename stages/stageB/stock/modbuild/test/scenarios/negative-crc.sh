# SPDX-License-Identifier: GPL-2.0
# NEGATIVE control "negative-crc": psl_msm_pcie_stub built WITHOUT --stock-crc (its exports carry
# the natural gendwarfksyms CRCs of our prototypes).  copro_pcie must be refused with
# "disagrees about version of symbol msm_pcie_*" (EINVAL).
for m in bd_event trace_console hmd_pm copro_pm psl_ipc_logging_stub psl_msm_pcie_stub copro_pcie; do
	load $m.ko
done
grep -E "^(copro_pcie|psl_)" /proc/modules | cut -d' ' -f1
