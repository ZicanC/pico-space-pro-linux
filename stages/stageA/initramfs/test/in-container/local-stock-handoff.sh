#!/bin/bash
# 仅本地：真实的原厂 vendor_boot ramdisk + 本地合并的 init_boot ramdisk（原厂 init → /init.android），
# 在 QEMU 里验证 PSL 能把控制权交给真正的原厂第一阶段 init。原厂模块与测试内核版本不符，加载失败是预期的。
#   /stock : vendor_boot 解包目录（只读）  /lo : out/local-only（只读）  /k : 测试内核  /logs : logs/local-only
set -uo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq >/dev/null; apt-get install -y -qq --no-install-recommends qemu-system-arm >/dev/null
cat /stock/vendor_ramdisk00 /lo/init_boot-ramdisk.psl+stock.cpio.lz4 > /tmp/rd
run() {  # $1=名字 $2=cmdline
  timeout 120 qemu-system-aarch64 -M virt -cpu max -smp 2 -m 2048 -accel tcg,thread=multi -display none -serial stdio \
    -monitor none -nic none -no-reboot -kernel /k/Image -initrd /tmp/rd -append "$2" < /dev/null > /logs/$1.log 2>&1
  tr -d '\r' < /logs/$1.log > /tmp/l && mv /tmp/l /logs/$1.log
  echo "== $1"
  grep -E "psl-init: (回到 Android|模块阶段|WARN)|init: init first stage started|init: .*(Failed|failed)|Kernel panic" /logs/$1.log | awk '!s[$0]++' | head -12
}
run L1-psl-boot-android "console=ttyAMA0 panic=-1 psl.boot=android"
run L2-no-root-fallback "console=ttyAMA0 panic=-1 psl.rootwait=1 psl.fallback-timeout=0"
ok=0
grep -q "init: init first stage started" /logs/L1-psl-boot-android.log && grep -q "回到 Android：psl.boot=android" /logs/L1-psl-boot-android.log && echo "PASS: L1 原厂第一阶段 init 已接手（psl.boot=android）" || { echo "FAIL: L1"; ok=1; }
grep -q "init: init first stage started" /logs/L2-no-root-fallback.log && grep -q "回到 Android" /logs/L2-no-root-fallback.log && echo "PASS: L2 找不到 Linux 根时回退到原厂 init" || { echo "FAIL: L2"; ok=1; }
exit $ok
