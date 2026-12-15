#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# Evidence runs for the initramfs features added in P1 (mainline stage B kernel, base variant):
#   repro    two builds of the same inputs are byte-identical; a different SOURCE_DATE_EPOCH
#            gives a different archive                       -> logs/p1-infra-initramfs-repro.log
#   icount   resident mdev -d: /dev/psl_late appears ~3 s after insmod while the payload waits,
#            and disappears on rmmod; auxiliary bus binding (psl_auxtest); a glibc program from
#            /payload/lib (psl-dynrun, dlopen, direct exec through /lib/ld-linux-aarch64.so.1);
#            norandmaps (--icount): two runs have the same layout
#                                                            -> logs/p1-infra-initramfs-icount.log
#   aslr     the same without --icount/norandmaps: randomize_va_space=2, layouts differ
#                                                            -> logs/p1-infra-initramfs-aslr.log
#   scan     negative control psl.mdev=scan: the late node does NOT appear during the payload
#                                                            -> logs/p1-infra-initramfs-scan.log
#
#   initramfs/test/run-tests.sh [repro|icount|aslr|scan|all]
# Needs: out/kernel/base (kernel/build-kernel.sh base); builds the two test modules and dynhello.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../env.sh"
stageb_docker_gate   # 测试模块、initramfs 和 QEMU 都在工具容器里；drun 有的在 $(...) / 管道里：开头就拦
T=$OUT_DIR/kernel/test/initramfs-test
mkdir -p "$T"
what=${1:-all}

prepare() {
  WERROR=1 KMI_STRICT=1 bash "$STAGEB_DIR/kernel/build-ext-module.sh" "$HERE/late_misc" "$OUT_DIR/kernel/base/test/late_misc" base W=1 > "$T/late_misc.build.log" 2>&1
  WERROR=1 KMI_STRICT=1 bash "$STAGEB_DIR/kernel/build-ext-module.sh" "$STAGEB_DIR/kernel/test/auxbus" "$OUT_DIR/kernel/base/test/auxbus" base W=1 > "$T/auxbus.build.log" 2>&1
  drun -- gcc -O2 -Wall -Wextra -o /stageb/out/kernel/test/dynhello /stageb/initramfs/test/dynhello.c
  printf '%s\n' "/stageb/out/kernel/base/test/late_misc/psl_late_misc.ko delay_ms=3000" \
                "/stageb/out/kernel/base/test/auxbus/psl_auxtest.ko" > "$T/modules.list"
}

repro() {
  local log=$LOG_DIR/p1-infra-initramfs-repro.log a b c
  {
    echo "### initramfs reproducibility $(date -u +%FT%TZ), build-initramfs.sh sha256 $(shasum -a 256 "$STAGEB_DIR/initramfs/build-initramfs.sh" | cut -c1-16), init $(shasum -a 256 "$STAGEB_DIR/initramfs/init" | cut -c1-16)"
    for n in a b; do
      echo "### build $n: -m modules.list -p initramfs/test/payload -B out/kernel/test/dynhello (SOURCE_DATE_EPOCH default)"
      bash "$STAGEB_DIR/initramfs/build-initramfs.sh" -o "$T/repro-$n.cpio.gz" -m "$T/modules.list" -p "$HERE/payload" -B "$OUT_DIR/kernel/test/dynhello" 2>&1
    done
    echo "### build c: same inputs, SOURCE_DATE_EPOCH=1700000001"
    SOURCE_DATE_EPOCH=1700000001 bash "$STAGEB_DIR/initramfs/build-initramfs.sh" -o "$T/repro-c.cpio.gz" -m "$T/modules.list" -p "$HERE/payload" -B "$OUT_DIR/kernel/test/dynhello" 2>&1
    a=$(shasum -a 256 "$T/repro-a.cpio.gz" | cut -d' ' -f1); b=$(shasum -a 256 "$T/repro-b.cpio.gz" | cut -d' ' -f1); c=$(shasum -a 256 "$T/repro-c.cpio.gz" | cut -d' ' -f1)
    echo "### sha256 a=$a"; echo "### sha256 b=$b"; echo "### sha256 c=$c"
    echo "### content of build a (cpio -t, payload and lib part):"
    drun -- sh -c "zcat /stageb/out/kernel/test/initramfs-test/repro-a.cpio.gz | cpio -tv --quiet 2>/dev/null | grep -E ' (payload|lib)(/|\$)| bin/psl-'" 
    if [ "$a" = "$b" ] && [ "$a" != "$c" ]; then echo "### REPRO-RESULT PASS (a == b, c differs)"; else echo "### REPRO-RESULT FAIL"; fi
  } > "$log"
  rm -f "$T"/repro-?.cpio.gz
  grep '^### REPRO-RESULT' "$log" >&2
  grep -q '^### REPRO-RESULT PASS' "$log"
}

boot() {  # boot <tag> [run-mainline options...]
  local tag=$1; shift
  bash "$STAGEB_DIR/stock/bringup/run-mainline.sh" --log "p1-infra-initramfs-$tag" --workdir "$T/run-$tag" \
    --modules "$T/modules.list" --payload "$HERE/payload" --payload-bin "$OUT_DIR/kernel/test/dynhello" \
    --transcript none --timeout 300 "$@"
}

prepare
rc=0
case "$what" in repro|all) repro || rc=1 ;; esac
case "$what" in icount|all)
  boot icount --icount \
    --expect '^itest: randomize_va_space=0 mdev=daemon' --expect '^itest: late-node: PRESENT' \
    --expect '^itest: late-node-removal: GONE' \
    --expect '^itest: aux: device=present parent=psl_auxtest_parent driver=psl_auxtest probed=1' \
    --expect 'psl_auxtest: unloaded, probed=1 removed=1' --expect '^itest: dynrun: rc=0,0' \
    --expect '^dynhello: glibc [0-9.]+ dlopen\(libc.so.6\)=ok dlsym=' \
    --expect '^itest: layout-equal: yes' --expect '^itest: direct-exec: rc=0' || rc=1 ;;
esac
case "$what" in aslr|all)
  boot aslr --expect '^itest: randomize_va_space=2' --expect '^itest: late-node: PRESENT' \
    --expect '^itest: layout-equal: no' --expect '^itest: dynrun: rc=0,0' || rc=1 ;;
esac
case "$what" in scan|all)
  boot scan --icount --append psl.mdev=scan --expect '^itest: randomize_va_space=0 mdev=scan' \
    --expect '^psl-init: settings: mdev=scan pid=none' --expect '^itest: late-node: ABSENT' || rc=1 ;;
esac
exit "$rc"
