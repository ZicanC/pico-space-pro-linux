#!/bin/bash
# Re-runs every device-tree step of P0 and writes the evidence logs (docs/p0-dt.md):
#   logs/p0-dt-stock-extract.log         stock base+overlay merge, copro node extraction, board variants
#   logs/p0-dt-modof.log                 DT/GPIO/pinctrl lookups made by the copro modules (modof.py)
#   logs/p0-dt-qemu-override[-pinned].log  what QEMU virt rewrites in a user -dtb (Debian / pinned QEMU)
#   logs/p0-dt-qemu-compare.log          machine-generated virt tree: Debian QEMU 10.0.13 vs pinned 11.1.4
#   logs/p0-dt-build.log                 virt-copro.dtb (pinned QEMU) + virt-copro-qemu10.dtb, twice each
#   logs/p0-dt-check-virt-vs-stock.log   every remaining difference between the virt and stock nodes
#   logs/p0-dt-boot-*.log                boot matrix (stock / stagea / stageb kernels, 3 topologies)
#   logs/p0-dt-summary.log               one line per step
# usage: run-all.sh [--skip-extract]
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../../env.sh"
D="$HERE/.."
SUM="$LOG_DIR/p0-dt-summary.log"
: > "$SUM"
note() { echo "$*" | tee -a "$SUM"; }
note "## p0-dt run-all $(date -u +%Y-%m-%dT%H:%M:%SZ)"

if [ "${1:-}" != --skip-extract ]; then
  bash "$D/extract-stock.sh" --all-swan > "$LOG_DIR/p0-dt-stock-extract.log" 2>&1 && rc=0 || rc=$?
  note "extract-stock --all-swan: rc=$rc, $(grep -c 'identical' "$LOG_DIR/p0-dt-stock-extract.log") identical, $(grep -c 'difference(s)' "$LOG_DIR/p0-dt-stock-extract.log") different variant(s)"
fi

MODS="copro_pcie copro_liteipc copro_virtio copro_litequeue copro_literpc copro_pm hmd_pm bd_event copro_boot
      copro_reset copro_ramdump copro_thermal copro_vtty copro_nv copro_rmtfs copro_mesh copro_sensor copro_als
      time_sync mspidev copro_common copro_diag copro_hdma copro_test"
# shellcheck disable=SC2086
drun -e PYTHONDONTWRITEBYTECODE=1 -- bash -c 'cd /fwfs/vendor_dlkm/lib/modules &&
  python3 /stageb/stock/dts/modof.py --json /stageb/out/dts/stock/modof.json $(for m in '"$(echo $MODS)"'; do echo $m.ko; done)' \
  > "$LOG_DIR/p0-dt-modof.log" 2>&1 && rc=0 || rc=$?
note "modof: rc=$rc, $(grep -c '^## ' "$LOG_DIR/p0-dt-modof.log") modules"

for q in debian pinned; do
  bash "$HERE/qemu-dtb-override-test.sh" "$q" > /dev/null 2>&1 && rc=0 || rc=$?
  note "qemu override test ($q): rc=$rc"
done
bash "$HERE/qemu-version-compare.sh" > /dev/null 2>&1 && rc=0 || rc=$?
note "qemu version compare (10.0.13 vs pinned): rc=$rc, $(grep -c '^[-+~]\(prop\|node\)' "$LOG_DIR/p0-dt-qemu-compare.log") diff line(s)"

{
  for i in 1 2; do
    bash "$D/make-virt-dtb.sh" -P -o "$OUT_DIR/dts/virt-copro.dtb"
    bash "$D/make-virt-dtb.sh" -o "$OUT_DIR/dts/virt-copro-qemu10.dtb"
  done
} > "$LOG_DIR/p0-dt-build.log" 2>&1 && rc=0 || rc=$?
note "make-virt-dtb: rc=$rc; $(grep '^sha256' "$LOG_DIR/p0-dt-build.log" | awk '{print $3, $2}' | tr '\n' ' ')"
drun -e PYTHONDONTWRITEBYTECODE=1 -- python3 /stageb/stock/dts/check-virt-vs-stock.py \
  /stageb/out/dts/stock/vb009-dtbo074/stock-copro.json /stageb/out/dts/virt-copro.dtb \
  > "$LOG_DIR/p0-dt-check-virt-vs-stock.log" 2>&1 && rc=0 || rc=$?
note "check-virt-vs-stock: rc=$rc; $(tail -1 "$LOG_DIR/p0-dt-check-virt-vs-stock.log")"

boot() { # kind topo qemu ep [tag]
  local log=p0-dt-boot-$1-topo$2 rc
  [ "$3" = debian ] || log=$log-$3
  [ "$4" = testdev ] || log=$log-$4
  QEMU=$3 EP=$4 TIMEOUT=300 timeout 600 bash "$HERE/boot-test.sh" "$1" "$2" > /dev/null 2>&1 && rc=0 || rc=$?
  if [ -n "${5:-}" ]; then cp "$LOG_DIR/$log.log" "$LOG_DIR/$log-$5.log"; log=$log-$5; fi
  note "boot $1 topo$2 qemu=$3 ep=$4${5:+ ($5)}: rc=$rc; $(grep -a "^RESULT" "$LOG_DIR/$log.log" || echo "no RESULT line")"
}
boot stock 0 pinned vivian run1
boot stock 0 pinned vivian
boot stock 1 pinned vivian
boot stock 2 pinned vivian
boot stock 0 debian testdev
boot stock 1 debian testdev
boot stock 2 debian testdev
boot stagea 0 pinned vivian
[ ! -f "$OUT_DIR/kernel/base/Image" ] || boot stageb 0 pinned vivian
note "## done $(date -u +%Y-%m-%dT%H:%M:%SZ)"
