#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# build-ext-module.sh - build an out-of-tree kernel module for the UNMODIFIED stock GKI kernel
# ("6.12.58-android16-6-maybe-dirty-4k") and check it statically against the stock ABI.
#
#   build-ext-module.sh [options] <src-dir> <out-dir>
#
#   <src-dir>   directory with a Kbuild (or Makefile) file and the sources; copied to a
#               scratch directory in the container, the source tree stays clean
#   <out-dir>   receives *.ko, Module.symvers, build.log, check.txt (created)
#
#   --extra-symbols FILE   Module.symvers of another out-of-tree module this one imports
#                          from (repeatable; KBUILD_EXTRA_SYMBOLS)
#   --include DIR          add -I DIR (repeatable; e.g. a header shared with userspace)
#   --stock-crc            the module stands in for a stock vendor module: give every export
#                          that the stock ABI lists as a module export the stock CRC
#                          (tools/crc_override.py; natural vs stock CRC is logged)
#   --no-check             skip tools/check_ko.py
#
# The kcfi expectations file <src-dir>/kcfi-expect.txt is used by check_ko.py if present.
# Paths must lie below stageb-qemu (they are mounted at /stageb in the container).
# Needs the build tree prepared by setup-ack.sh (docker volume psl-stageb-ack).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
usage() { sed -n '4,24p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 2; }

EXTRA=() INCS=() STOCK_CRC=0 CHECK=1
while [ $# -gt 0 ]; do
  case "$1" in
    --extra-symbols) EXTRA+=("$2"); shift 2 ;;
    --include) INCS+=("$2"); shift 2 ;;
    --stock-crc) STOCK_CRC=1; shift ;;
    --no-check) CHECK=0; shift ;;
    -h|--help) usage ;;
    --) shift; break ;;
    -*) echo "build-ext-module.sh: unknown option $1" >&2; exit 2 ;;
    *) break ;;
  esac
done
[ $# -eq 2 ] || usage
SRC=$1 OUT=$2

# ---------------------------------------------------------------- host side
if [ ! -e /.dockerenv ]; then
  # shellcheck source=../../env.sh
  source "$HERE/../../env.sh"
  to_c() {
    local p
    case "$1" in /*) p=$1 ;; *) p=$PWD/$1 ;; esac
    mkdir -p "$(dirname "$p")"
    p="$(cd "$(dirname "$p")" && pwd)/$(basename "$p")"
    case "$p" in
      "$STAGEB_DIR"/*) echo "/stageb/${p#"$STAGEB_DIR"/}" ;;
      *) die "path must be below $STAGEB_DIR: $1" ;;
    esac
  }
  args=()
  for f in ${EXTRA[@]+"${EXTRA[@]}"}; do args+=(--extra-symbols "$(to_c "$f")"); done
  for d in ${INCS[@]+"${INCS[@]}"}; do args+=(--include "$(to_c "$d")"); done
  [ "$STOCK_CRC" = 1 ] && args+=(--stock-crc)
  [ "$CHECK" = 0 ] && args+=(--no-check)
  drun --name "psl-stageb-modbuild-$$" -v psl-stageb-ack:/ack -- \
    /stageb/stock/modbuild/build-ext-module.sh ${args[@]+"${args[@]}"} "$(to_c "$SRC")" "$(to_c "$OUT")"
  exit $?
fi

# ----------------------------------------------------------- container side
ACK_SRC=/ack/src ACK_OBJ=/ack/out/stock
[ -f "$ACK_OBJ/.psl-stamp" ] || { echo "build-ext-module.sh: build tree not prepared, run setup-ack.sh" >&2; exit 1; }
[ -d "$SRC" ] || { echo "build-ext-module.sh: no such directory: $SRC" >&2; exit 1; }
name=$(basename "$SRC")
B=/tmp/extmod/$name
rm -rf "$B"; mkdir -p "$B" "$OUT"
cp -a "$SRC/." "$B/"

kcflags=""
for d in ${INCS[@]+"${INCS[@]}"}; do kcflags="$kcflags -I$d"; done
MK=(make -C "$ACK_SRC" O="$ACK_OBJ" ARCH=arm64 LLVM=-19 KCONFIG_EXT_PREFIX=/ack/compat/
    M="$B" -j"$(( ${JOBS:-4} > 4 ? 4 : ${JOBS:-4} ))")
[ -n "$kcflags" ] && MK+=(KCFLAGS="${kcflags# }")
[ ${#EXTRA[@]} -gt 0 ] && MK+=(KBUILD_EXTRA_SYMBOLS="${EXTRA[*]}")

log=$OUT/build.log
{
  echo "# build-ext-module.sh $(date -u +%FT%TZ)"
  echo "# src=$SRC out=$OUT stock_crc=$STOCK_CRC extra=${EXTRA[*]:-} include=${INCS[*]:-}"
  echo "# kernelrelease $(cat "$ACK_OBJ/include/config/kernel.release")"
  echo "# $(clang-19 --version | head -1)"
} > "$log"
set +e
"${MK[@]}" modules >> "$log" 2>&1
rc=$?
if [ $rc -eq 0 ] && [ "$STOCK_CRC" = 1 ]; then
  echo "# --stock-crc: natural vs stock CRC of the exports" >> "$log"
  python3 -I /stageb/stock/modbuild/tools/crc_override.py --symvers "$ACK_OBJ/Module.symvers" \
    --dir "$B" >> "$log" 2>&1 && rm -f "$B/Module.symvers" && "${MK[@]}" modules >> "$log" 2>&1
  rc=$?
fi
set -e
if [ $rc -ne 0 ]; then
  tail -40 "$log" >&2
  echo "build-ext-module.sh: build FAILED (rc=$rc), log: $log" >&2
  exit $rc
fi
rm -f "$OUT"/*.ko
cp "$B"/*.ko "$OUT/"
[ -f "$B/Module.symvers" ] && cp "$B/Module.symvers" "$OUT/Module.symvers"
grep -E '^ *(CC|LD|MODPOST|BTF|Skipping)|warning|error' "$log" | sed 's/^/  /' >&2 || true

if [ "$CHECK" = 1 ]; then
  cargs=(--abi /stageb/out/modbuild --ref-ko /fwfs/vendor_dlkm/lib/modules/copro_pcie.ko)
  for f in ${EXTRA[@]+"${EXTRA[@]}"}; do cargs+=(--extra-symvers "$f"); done
  [ -f "$SRC/kcfi-expect.txt" ] && cargs+=(--kcfi-expect "$SRC/kcfi-expect.txt")
  set +e
  python3 -I /stageb/stock/modbuild/tools/check_ko.py "${cargs[@]}" "$OUT"/*.ko > "$OUT/check.txt" 2>&1
  crc=$?
  set -e
  cat "$OUT/check.txt"
  [ $crc -eq 0 ] || { echo "build-ext-module.sh: static check FAILED" >&2; exit 3; }
fi
rm -rf "$B"
echo "build-ext-module.sh: OK -> $OUT" >&2
