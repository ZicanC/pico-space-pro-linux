#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# build-test.sh [base|debug|stock|all] - builds everything the psl_litequeue unit tests
# need, independent of the (concurrently developed) B1/B2 drivers:
#   out/p1-drv-lq/build/<variant>/{psl_vivian_pci,psl_vivian_mbox,psl_liteipc}/
#        B1/B2 interface-phase STUBS from the snapshot out/p1-drv-lq/stubs/src
#   out/p1-drv-lq/build/<variant>/mock_liteipc/psl_liteipc.ko   test double of B2b
#   out/p1-drv-lq/build/<variant>/psl_litequeue/{psl_litequeue,psl_vivian_testctl}.ko
#        from drivers/psl_litequeue (the module under test)
#   out/p1-drv-lq/payload/{run.sh,bin/lq_test}                   static test program
#   out/p1-drv-lq/lists/<variant>-{mock,stub}.list               initramfs module lists
# variant: base / debug = mainline 6.12.58-stageb(-debug) via kernel/build-ext-module.sh
# (W=1 C=1, WERROR=1; KMI_STRICT=1 for psl_litequeue), stock = stock GKI via
# stock/modbuild/build-ext-module.sh (check_ko.py must pass).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../../env.sh
source "$HERE/../../../env.sh"

T="$OUT_DIR/p1-drv-lq"
SNAP="$T/stubs/src"
DRV="$STAGEB_DIR/drivers"
[ -d "$SNAP/psl_vivian_pci" ] || die "missing stub snapshot $SNAP"
c() { echo "/stageb/${1#"$STAGEB_DIR"/}"; }

stage() {  # srcdir target dest
  local src=$1 tgt=$2 st=$3
  rm -rf "$st"; mkdir -p "$st"
  cp -a "$src/." "$st/"
  cp -a "$SNAP/include" "$st/include"
  cp "$SNAP/psl_compat.h" "$st/"
  if [ "$tgt" = stock ]; then
    printf '%s\n' 'PSL_TARGET := stock' 'ccflags-y += -DCONFIG_PSL_STOCK_GKI=1' > "$st/psl_target.mk"
  else
    printf '%s\n' 'PSL_TARGET := mainline' > "$st/psl_target.mk"
  fi
}

build() {  # variant name srcdir kmi extra-symvers...
  local var=$1 name=$2 src=$3 kmi=$4; shift 4
  local tgt=mainline st out log
  [ "$var" = stock ] && tgt=stock
  st="$T/stage/$var/$name"; out="$T/build/$var/$name"; log="$T/build/$var/$name.log"
  stage "$src" "$tgt" "$st"
  mkdir -p "$out"
  if [ "$tgt" = mainline ]; then
    local ex=() s
    for s in "$@"; do ex+=("$(c "$s")"); done
    WERROR=1 KMI_STRICT=$kmi bash "$STAGEB_DIR/kernel/build-ext-module.sh" "$st" "$out" "$var" W=1 C=1 \
      ${ex[@]+"KBUILD_EXTRA_SYMBOLS=${ex[*]}"} > "$log" 2>&1 || { tail -30 "$log"; die "$var/$name failed"; }
    grep -E 'kmi: |warning/error|EXTMOD-DONE' "$log" | sed "s|^|  $var/$name: |"
  else
    local ex=() s
    for s in "$@"; do ex+=(--extra-symbols "$s"); done
    bash "$STAGEB_DIR/stock/modbuild/build-ext-module.sh" ${ex[@]+"${ex[@]}"} "$st" "$out" > "$log" 2>&1 ||
      { tail -40 "$log"; die "$var/$name failed"; }
    grep -E 'RESULT|FAIL' "$out/check.txt" | sed "s|^|  $var/$name: |"
  fi
  [ -f "$out/Module.symvers" ] || : > "$out/Module.symvers"
}

lists() {  # variant
  local var=$1 b="$T/build/$1" l="$T/lists"
  mkdir -p "$l"
  {
    echo "# psl_litequeue unit test ($var): B1/B2 stubs + mock psl_liteipc"
    echo "$(c "$b/psl_vivian_pci/psl_vivian_pci.ko")"
    echo "$(c "$b/psl_vivian_mbox/psl_vivian_mbox.ko")"
    echo "$(c "$b/mock_liteipc/psl_liteipc.ko") lq_reply=@REPLY@"
    echo "$(c "$b/psl_litequeue/psl_litequeue.ko") test_hooks=1"
    echo "$(c "$b/psl_litequeue/psl_vivian_testctl.ko")"
  } > "$l/$var-mock.list"
  {
    echo "# psl_litequeue unit test ($var): B1/B2 stubs (psl_liteipc stub: open -> -ENOSYS)"
    echo "$(c "$b/psl_vivian_pci/psl_vivian_pci.ko")"
    echo "$(c "$b/psl_vivian_mbox/psl_vivian_mbox.ko")"
    echo "$(c "$b/psl_liteipc/psl_liteipc.ko")"
    echo "$(c "$b/psl_litequeue/psl_litequeue.ko") test_hooks=1"
    echo "$(c "$b/psl_litequeue/psl_vivian_testctl.ko")"
  } > "$l/$var-stub.list"
}

build_variant() {
  local v=$1 b="$T/build/$1"
  log "== $v"
  build "$v" psl_vivian_pci "$SNAP/psl_vivian_pci" 1
  build "$v" psl_vivian_mbox "$SNAP/psl_vivian_mbox" 1 "$b/psl_vivian_pci/Module.symvers"
  build "$v" psl_liteipc "$SNAP/psl_liteipc" 1 "$b/psl_vivian_pci/Module.symvers" \
    "$b/psl_vivian_mbox/Module.symvers"
  build "$v" mock_liteipc "$HERE/mock_liteipc" 0 "$b/psl_vivian_pci/Module.symvers" \
    "$b/psl_vivian_mbox/Module.symvers"
  build "$v" psl_litequeue "$DRV/psl_litequeue" 1 "$b/psl_vivian_pci/Module.symvers" \
    "$b/psl_vivian_mbox/Module.symvers" "$b/psl_liteipc/Module.symvers"
  # the mock must export the stub's CRCs (psl_litequeue is linked against the stub)
  diff <(awk '{print $1, $2}' "$b/psl_liteipc/Module.symvers" | sort) \
       <(awk '{print $1, $2}' "$b/mock_liteipc/Module.symvers" | sort) > /dev/null ||
    die "$v: mock psl_liteipc CRCs differ from the stub"
  echo "  $v: mock psl_liteipc exports = stub exports (CRC)"
  lists "$v"
}

payload() {
  mkdir -p "$T/payload/bin"
  cp "$HERE/payload/run.sh" "$T/payload/run.sh"
  chmod +x "$T/payload/run.sh"
  drun -- gcc -static -O2 -Wall -Wextra -Werror -o "$(c "$T/payload/bin/lq_test")" \
    "$(c "$HERE/lq_test.c")"
  echo "  lq_test: $(file -b "$T/payload/bin/lq_test" | cut -c1-60)"
}

what=${1:-all}
case "$what" in
  base|debug|stock) build_variant "$what"; payload ;;
  all) build_variant base; build_variant debug; build_variant stock; payload ;;
  payload) payload ;;
  *) die "usage: build-test.sh [base|debug|stock|all|payload]" ;;
esac
rm -rf "$T/stage"
log "build-test: OK ($what)"
