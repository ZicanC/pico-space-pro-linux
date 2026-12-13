#!/bin/bash
# 仅本地：真实的原厂 vendor_boot ramdisk + 本地合并的 init_boot ramdisk（原厂 init → /init.android），
# 在 QEMU 里验证 PSL 能把控制权交给真正的原厂第一阶段 init。原厂模块与测试内核版本不符，加载失败是预期的。
#   /stock : vendor_boot 解包目录（只读）  /lo : out/local-only（只读）  /k : 测试内核  /logs : logs/local-only
# 原生（M5.8，PSL_QEMU_NATIVE=1）：直接在 Mac 上跑（Homebrew QEMU），目录由 QSTOCK QLO QK QLOGS 给出，PSL_QEMU_ACCEL=hvf|tcg
set -uo pipefail
STOCK=${QSTOCK:-/stock} LO=${QLO:-/lo} K=${QK:-/k} LOGS=${QLOGS:-/logs}
if [ "${PSL_QEMU_NATIVE:-0}" = 1 ]; then
  for d in /opt/homebrew/opt/coreutils/libexec/gnubin /usr/local/opt/coreutils/libexec/gnubin; do [ -d $d ] && PATH=$d:$PATH; done
  export PATH LC_ALL=C
  T=$(mktemp -d "${TMPDIR:-/tmp}/psl-lsh.XXXXXX"); trap 'rm -rf "$T"' EXIT
else
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq >/dev/null; apt-get install -y -qq --no-install-recommends qemu-system-arm >/dev/null
  T=/tmp
fi
case "${PSL_QEMU_ACCEL:-tcg}" in
  hvf) MACH=(-M "virt,gic-version=3" -cpu host -accel hvf) ;;
  *) MACH=(-M virt -cpu max -accel "tcg,thread=multi") ;;
esac
cat $STOCK/vendor_ramdisk00 $LO/init_boot-ramdisk.psl+stock.cpio.lz4 > $T/rd
run() {  # $1=名字 $2=cmdline
  timeout 120 qemu-system-aarch64 "${MACH[@]}" -smp 2 -m 2048 -display none -serial stdio \
    -monitor none -nic none -no-reboot -kernel $K/Image -initrd $T/rd -append "$2" < /dev/null > $LOGS/$1.log 2>&1
  tr -d '\r' < $LOGS/$1.log > $T/l && mv $T/l $LOGS/$1.log
  echo "== $1"
  grep -E "psl-init: (回到 Android|模块阶段|WARN)|init: init first stage started|init: .*(Failed|failed)|Kernel panic" $LOGS/$1.log | awk '!s[$0]++' | head -12
}
run L1-psl-boot-android "console=ttyAMA0 panic=-1 psl.boot=android"
run L2-no-root-fallback "console=ttyAMA0 panic=-1 psl.rootwait=1 psl.fallback-timeout=0"
ok=0
grep -q "init: init first stage started" $LOGS/L1-psl-boot-android.log && grep -q "回到 Android：psl.boot=android" $LOGS/L1-psl-boot-android.log && echo "PASS: L1 原厂第一阶段 init 已接手（psl.boot=android）" || { echo "FAIL: L1"; ok=1; }
grep -q "init: init first stage started" $LOGS/L2-no-root-fallback.log && grep -q "回到 Android" $LOGS/L2-no-root-fallback.log && echo "PASS: L2 找不到 Linux 根时回退到原厂 init" || { echo "FAIL: L2"; ok=1; }
exit $ok
