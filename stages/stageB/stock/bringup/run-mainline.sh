#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# run-mainline.sh - P1/P2 bring-up runner on the MAINLINE stage B kernel:
#   out/kernel/<variant>/Image (6.12.58-stageb[-debug], kernel/build-kernel.sh)
#   + our driver modules (module list, see below)
#   + QEMU's built-in device tree (default; the stage B drivers bind by PCI id and need no DT)
#     or --dtb FILE
#   + vivian-ep on the pinned QEMU (qemu/run-qemu.sh)
#   + a payload (default: stock/bringup/payload, state dump after --wait guest seconds).
#
#   stock/bringup/run-mainline.sh [--variant base|debug] [options]
#
# Default module list, first one that exists:
#   out/drivers/mainline/<variant>/modules.list     (proposed convention for the P2 drivers)
#   out/drivers/mainline/modules.list
#   otherwise only the variant's own rpmsg_ns.ko (out/kernel/<variant>/modules/): boot +
#   vivian-ep enumeration, nothing binds the endpoint yet.
# A module list uses the initramfs/build-initramfs.sh -m format (container paths /stageb/...).
#
# Example (enumeration check, deterministic):
#   stock/bringup/run-mainline.sh --icount --log p1-infra-mainline-enum --wait 5
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$HERE/lib.sh"

br_usage() {
  sed -n '3,23p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
  echo "  --variant base|debug  mainline kernel variant (default base)"
  br_common_usage
}

br_parse_extra() {
  case "$1" in
    --variant) BR_VARIANT=$2; BR_SHIFT=2; return 0 ;;
  esac
  return 1
}

br_default_dtb() { printf builtin; }

br_default_modules() {
  local f
  for f in "$OUT_DIR/drivers/mainline/$BR_VARIANT/modules.list" "$OUT_DIR/drivers/mainline/modules.list"; do
    if [ -f "$f" ]; then
      echo "# from $(br_c "$f")"
      cat "$f"
      return 0
    fi
  done
  echo "# no out/drivers/mainline module list yet: only the variant's rpmsg_ns.ko"
  echo "$(br_c "$OUT_DIR/kernel/$BR_VARIANT/modules/rpmsg_ns.ko")"
}

br_parse "$@"
case "$BR_VARIANT" in base|debug) ;; *) die "--variant must be base or debug" ;; esac
KERNEL_HOST=$OUT_DIR/kernel/$BR_VARIANT/Image
[ -f "$KERNEL_HOST" ] || die "mainline kernel not built: $KERNEL_HOST (kernel/build-kernel.sh $BR_VARIANT)"
# the debug variant needs ~50 s to /init under TCG and is slower overall
[ "$BR_VARIANT" = base ] || [ "$BR_TIMEOUT" != 600 ] || BR_TIMEOUT=1200
br_run mainline "$(br_c "$KERNEL_HOST")" "$KERNEL_HOST" \
  "console=ttyAMA0 earlycon loglevel=8 psl.insmod_timeout=200" \
  "vivian-ep enumerated|^0000:0[04]:0[02]\.0 id=0x1e93:0x100b" \
  "endpoint bound to a driver|^bringup: endpoint .* driver=[^-]" \
  "32 MSI (MME=5)|MSI@0x50 enabled=1 capable=32 \(MMC=5\) enabled_vectors=32 \(MME=5\)" \
  "auxiliary devices|^bringup: auxiliary devices: [^ ]"
