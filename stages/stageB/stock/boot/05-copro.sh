#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# Experiments d and e: the stock copro stack on the stock kernel in QEMU virt,
# no Vivian PCI device, QEMU's own device tree.
#   d  copro_pcie, copro_liteipc, copro_virtio, copro_literpc, copro_litequeue
#      and for information time_sync, copro_hdma, copro_common, with their
#      complete REAL dependency closure (modinfo depends=, modclosure.py)
#   e  the same modules in the order of copro-modules.order (#OPT lines enabled)
#      WITHOUT the two stub modules: shows that the only unresolved imports are
#      the ones the stubs have to provide
#
#   05-copro.sh [d|e ...]       (default: both)
# Logs: logs/p0-stock-boot-d-copro-real.log, logs/p0-stock-boot-e-copro-order.log
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

want=" ${*:-d e} "
if [[ "$want" == *" d "* ]]; then
  run_exp d-copro-real "$(closure_list d-copro-real copro_pcie copro_liteipc copro_virtio copro_literpc \
    copro_litequeue time_sync copro_hdma copro_common)" "$B/payloads/d-copro" ""
fi
if [[ "$want" == *" e "* ]]; then
  sed 's|^#OPT ||' "$B/copro-modules.order" > "$O/lists/e-copro-order.list"
  run_exp e-copro-order "$O/lists/e-copro-order.list" "$B/payloads/d-copro" ""
fi
