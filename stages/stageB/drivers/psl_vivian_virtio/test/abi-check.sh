#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# abi-check.sh - layout checks behind the private struct psl_vrb_info of
# psl_vivian_virtio (docs/driver-plan.md 5 step 5 and 9: the transport reads
# num_bufs / buf_size / bufs_dma of the rpmsg bus driver's virtproc_info at
# DRIVER_OK without importing anything from it).
#
#   1. stock: struct virtproc_info of the SIGNED stock virtio_rpmsg_bus.ko (its
#      split BTF over out/modbuild/stock-vmlinux.btf), and struct virtio_device
#      member buf_size of the stock kernel BTF (psl_compat.h writes it);
#   2. mainline: struct virtproc_info of psl_virtio_rpmsg_bus as built here
#      (verbatim 6.12.58 copy + patches/, compiled once more with -g only for
#      this check);
#   3. every type psl_vivian_virtio.ko (stock build, DWARF) uses, against the
#      stock kernel BTF (pahole -J + stock/modbuild/tools/btf_diff.py --strict),
#      like stock/modbuild/abi-check.sh does for the stubs.
# Expected offsets (bytes): rvq 8, svq 16, rbufs 24, num_bufs 40, buf_size 44,
# bufs_dma 56; virtio_device.buf_size 984.
# Only type information (BTF / DWARF) of the stock module is read.
# Log: logs/p1-drv-virtio-abi.log (ABI_LOG overrides); scratch output in
# out/drivers/test-drv-virtio/abi/. Exit 0 = all OK.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=../../../env.sh
source "$S/env.sh"
LOG="${ABI_LOG:-$LOG_DIR/p1-drv-virtio-abi.log}"
A="$OUT_DIR/drivers/test-drv-virtio/abi"
KO_STOCK="$OUT_DIR/drivers/stock/psl_vivian_virtio/psl_vivian_virtio.ko"
[ -f "$KO_STOCK" ] || die "build the stock module first: drivers/build.sh stock psl_vivian_virtio"

# mainline VRB copy with patches applied, built with -g
rm -rf "$A"; mkdir -p "$A/vrb-src"
cp -a "$S/drivers/psl_virtio_rpmsg_bus/." "$A/vrb-src/"
rm -rf "$A/vrb-src/patches"
for p in "$S/drivers/psl_virtio_rpmsg_bus/patches"/*.patch; do
  [ -e "$p" ] || continue
  patch -p1 -F0 -N -s -d "$A/vrb-src" < "$p"
done
echo 'PSL_TARGET := mainline' > "$A/vrb-src/psl_target.mk"
{
  echo "# abi-check.sh $(date -u +%FT%TZ)"
  echo "== building psl_virtio_rpmsg_bus (patched) with -g for the layout check"
  KMI_STRICT=0 WERROR=0 "$S/kernel/build-ext-module.sh" "$A/vrb-src" "$A/vrb-out" base \
    "CFLAGS_virtio_rpmsg_bus.o=-g" 2>&1 | grep -E 'extmod: .*\.ko|ERROR' || true
} 2>&1 | tee "$LOG"

drun --name "psl-stageb-drvvirtio-abi-$$" -- bash -c '
set -uo pipefail
rc=0
BASE=/stageb/out/modbuild/stock-vmlinux.btf
VRB=/fwfs/system_dlkm/lib/modules/virtio_rpmsg_bus.ko
off() {  # off <pahole output file> <member> -> decimal offset
  awk -v m="$2" '"'"'{ for (i = 1; i <= NF; i++) if ($i == m ";" || $i == "*" m ";") { if (match($0, /\/\*[ ]*[0-9]+/)) { s = substr($0, RSTART + 2, RLENGTH - 2); gsub(/ /, "", s); print s; exit } } }'"'"' "$1"
}
check() {  # check <label> <file> <member> <want>
  local got; got=$(off "$2" "$3")
  if [ "$got" = "$4" ]; then echo "  OK   $1 $3 @ $got"; else echo "  FAIL $1 $3 @ ${got:-missing}, want $4"; rc=1; fi
}
echo "== $(pahole --version); stock base BTF $BASE"
echo "== 1a. stock virtio_rpmsg_bus.ko: struct virtproc_info"
pahole --btf_base "$BASE" -C virtproc_info "$VRB" > /tmp/vrp-stock.txt 2>&1 || { cat /tmp/vrp-stock.txt; rc=1; }
sed "s/^/  | /" /tmp/vrp-stock.txt
for m in "rvq:8" "svq:16" "rbufs:24" "num_bufs:40" "buf_size:44" "bufs_dma:56"; do
  check stock-vrb /tmp/vrp-stock.txt "${m%%:*}" "${m##*:}"
done
echo "== 1b. stock kernel BTF: struct virtio_device.buf_size"
pahole -C virtio_device "$BASE" > /tmp/vdev-stock.txt 2>&1 || { cat /tmp/vdev-stock.txt; rc=1; }
grep -E "buf_size|size:" /tmp/vdev-stock.txt | sed "s/^/  | /"
check stock-kernel /tmp/vdev-stock.txt buf_size 984
echo "== 2. mainline psl_virtio_rpmsg_bus (patched copy, -g): struct virtproc_info"
O=/stageb/out/drivers/test-drv-virtio/abi/vrb-out/build/virtio_rpmsg_bus.o
# pahole 1.30 prints the DWARF type of this clang-19 object but exits 1 ("Invalid
# argument") on it: judge by the printed layout (a missing member is a FAIL below)
pahole -F dwarf -C virtproc_info "$O" > /tmp/vrp-main.txt 2> /tmp/vrp-main.err || true
grep -q "^struct virtproc_info {" /tmp/vrp-main.txt || { cat /tmp/vrp-main.err; rc=1; }
sed "s/^/  | /" /tmp/vrp-main.txt
for m in "rvq:8" "svq:16" "rbufs:24" "num_bufs:40" "buf_size:44" "bufs_dma:56"; do
  check mainline-vrb /tmp/vrp-main.txt "${m%%:*}" "${m##*:}"
done
echo "== 3. psl_vivian_virtio.ko (stock build): every type it uses vs the stock kernel BTF"
KO=/stageb/out/drivers/stock/psl_vivian_virtio/psl_vivian_virtio.ko
pahole -J --btf_encode_detached=/tmp/pvv.btf "$KO" 2> /tmp/pahole.err || { cat /tmp/pahole.err; rc=1; }
python3 -I /stageb/stock/modbuild/tools/btf_diff.py "$BASE" /tmp/pvv.btf --strict \
  --report /stageb/out/drivers/test-drv-virtio/abi/psl_vivian_virtio-stock.report | sed "s/^/  /"
[ "${PIPESTATUS[0]}" -eq 0 ] || rc=1
echo "  full report: out/drivers/test-drv-virtio/abi/psl_vivian_virtio-stock.report"
echo "ABI-CHECK: $([ $rc -eq 0 ] && echo PASS || echo FAIL)"
exit $rc
' 2>&1 | tee -a "$LOG"
exit "${PIPESTATUS[0]}"
