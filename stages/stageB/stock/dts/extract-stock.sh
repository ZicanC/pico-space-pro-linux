#!/bin/bash
# Merge the stock base DTB with a board overlay (fdtoverlay) and extract the copro-relevant
# nodes (dtx.py).  Everything derived from vendor files stays under out/dts/stock/.
#   usage: extract-stock.sh [BASE_IDX [DTBO_IDX]]     default: 009 (Canoe v2) + 074 (swan-pvt)
#          extract-stock.sh --all-swan                 also merge 064..076 and compare with 074
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../env.sh"

in_container() {
  set -euo pipefail
  local base=$1 ovl=$2 scan=${3:-1}
  local out=/stageb/out/dts/stock tag="vb$1-dtbo$2"
  mkdir -p "$out/$tag"
  fdtoverlay -i "/fw/dt/blobs/vendor_boot_$base.dtb" -o "$out/merged-$tag.dtb" "/fw/dt/blobs/dtbo_$ovl.dtb"
  local mods=()
  if [ "$scan" = 1 ]; then
    mods=(--modules-dir /fwfs/vendor_dlkm/lib/modules --modules-dir /fwfs/system_dlkm/lib/modules
          --modules-dir /fw/boot/vendor_boot/vendor_ramdisk00.d --kernel /fw/boot/boot/kernel
          --userspace-bin /fwfs/vendor/bin/bootsrv)
  fi
  python3 /stageb/stock/dts/dtx.py --merged "$out/merged-$tag.dtb" \
    --overlay "/fw/dt/blobs/dtbo_$ovl.dtb" --base "/fw/dt/blobs/vendor_boot_$base.dtb" \
    "${mods[@]}" --out-dir "$out/$tag" | sed "s/^/[$tag] /"
}

if [ "${1:-}" = "--in-container" ]; then
  shift
  if [ "$1" = "--all-swan" ]; then
    in_container 009 074 1
    for o in 064 065 066 067 068 069 070 071 072 073 075 076; do in_container 009 "$o" 0; done
    for b in 010 015 016 007 008; do in_container "$b" 074 0; done
    cd /stageb/out/dts/stock
    echo "## copro node set: other swan overlays vs swan-pvt (dtbo_074), base vendor_boot_009"
    python3 /stageb/stock/dts/dtx-compare.py vb009-dtbo074/stock-copro.json \
      $(for o in 064 065 066 067 068 069 070 071 072 073 075 076; do echo "vb009-dtbo$o/stock-copro.json"; done)
    echo "## copro node set: other canoe/canoep base DTBs vs vendor_boot_009, overlay dtbo_074"
    python3 /stageb/stock/dts/dtx-compare.py vb009-dtbo074/stock-copro.json \
      $(for b in 010 015 016 007 008; do echo "vb$b-dtbo074/stock-copro.json"; done)
  else
    in_container "${1:-009}" "${2:-074}" 1
  fi
  exit 0
fi

drun -e PYTHONDONTWRITEBYTECODE=1 -- bash /stageb/stock/dts/extract-stock.sh --in-container "$@"
