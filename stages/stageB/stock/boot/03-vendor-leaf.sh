#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# Experiment b: the vendor "leaf" modules that copro_pcie.ko imports from, on the
# stock kernel in QEMU virt (no Qualcomm hardware, no matching DT nodes):
#   b1: bd_event, trace_console, hmd_pm, copro_pm      (no further dependencies)
#   b2: qcom_ipc_logging with its real closure          (minidump -> qcom_dma_heaps
#       -> mem_buf_dev -> gunyah RM ..., smem, qcom-scm, debug_symbol)
# The load order is computed from modinfo depends= (modclosure.py).
#
# Logs: logs/p0-stock-boot-b1-vendor-leaf.log, logs/p0-stock-boot-b2-ipc-logging.log
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

run_exp b1-vendor-leaf "$(closure_list b1-vendor-leaf bd_event trace_console hmd_pm copro_pm)" "" ""
run_exp b2-ipc-logging "$(closure_list b2-ipc-logging qcom_ipc_logging)" "" ""
