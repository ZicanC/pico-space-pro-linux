#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# Experiment c: the real pci-msm-drv.ko with its complete dependency closure
# (modinfo depends=, 31 modules) on the stock kernel in QEMU virt.  It is only
# wanted as provider of the msm_pcie_* symbols that copro_pcie.ko imports.
#
# Log: logs/p0-stock-boot-c-pci-msm.log
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

run_exp c-pci-msm "$(closure_list c-pci-msm pci-msm-drv)" "" ""
