#!/bin/bash
# 容器里：做一个临时 initramfs（静态 busybox + 阶段 A 的模块加载代码 + 原厂模块），在两个内核上各跑一次 QEMU。
set -uo pipefail
V=$1; W=/tmp/sm; rm -rf $W; mkdir -p $W/rd/{bin,proc,sys,dev,run,tmp,m}
cp /bin/busybox $W/rd/bin/busybox
for a in $(/bin/busybox --list); do ln -s busybox $W/rd/bin/$a 2>/dev/null; done
cp -r /fw/vendor_boot/vendor_ramdisk00.d/lib/modules $W/rd/m/vendor_boot
cp -r /fwfs/system_dlkm/lib/modules $W/rd/m/system_dlkm
cp -r /fwfs/vendor_dlkm/lib/modules $W/rd/m/vendor_dlkm
# 模块加载代码原样取自阶段 A 的 initramfs（init_functions 里的 mod_prepare/mod_load/mod_stage：按原厂 modules.dep 的顺序、
# softdep、blocklist），这里只换掉日志函数，并让 insmod 带超时、逐个记录结果
sed -n '/^# ---------- 模块加载/,/^# ---------- 调试 shell/p' /stagea-src/init_functions > $W/rd/modfuncs
grep -q '^mod_stage()' $W/rd/modfuncs || { echo "没能从阶段 A 的 init_functions 里取出模块加载函数"; exit 1; }
cat > $W/rd/init <<'I'
#!/bin/sh
export PATH=/bin
mount -t proc proc /proc; mount -t sysfs sysfs /sys
mount -t devtmpfs dev /dev 2>/dev/null || { mount -t tmpfs dev /dev; mknod /dev/console c 5 1; mknod /dev/null c 1 3; mknod /dev/kmsg c 1 11; }
mount -t tmpfs run /run
exec > /dev/console 2>&1
echo 0 > /proc/sys/kernel/panic_on_oops     # 某个原厂驱动在没有硬件的机器上出错时，只记下来，继续测后面的
echo 8 > /proc/sys/kernel/printk
R=/run/psl; LOG=$R/log; mkdir -p $R/mod
MOD_OK=0; MOD_FAIL=0; MOD_SKIP=0; MOD_DEFER=0; NO_DEVTMPFS=0
log() { echo "psl-modtest: $*"; }; warn() { echo "psl-modtest: WARN: $*"; }
uptime_s() { cut -d' ' -f1 /proc/uptime; }
rescan() { :; }
. /modfuncs
# 每次 insmod 最多 30 秒；结果一行一条：PSL-MOD <阶段> <模块> <ok|loaded|fail:原因|timeout>
insmod() {
	timeout 30 /bin/busybox insmod "$@"; local rc=$?
	[ $rc = 143 ] || [ $rc = 124 ] && { echo "timeout" ; return 1; }
	return $rc
}
echo "PSL-MODTEST begin kernel=$(uname -r) version=$(cat /proc/version | cut -c1-120)"
PSL_MODULES_DEFER="copro_reset copro_boot"      # 与阶段 A 的默认值相同：不跑 Vivian 的上电时序
mod_stage stage1 /m/vendor_boot modules.load /m/vendor_boot/modules.blocklist
mod_stage system_dlkm /m/system_dlkm ALL /m/vendor_dlkm/system_dlkm.modules.blocklist
mod_stage vendor_dlkm /m/vendor_dlkm modules.load /m/vendor_dlkm/modules.blocklist
sed 's/^/PSL-MOD /' $R/modules.log
echo "PSL-MODTEST summary ok=$MOD_OK fail=$MOD_FAIL blocked=$MOD_SKIP deferred=$MOD_DEFER lsmod=$(wc -l < /proc/modules) tainted=$(cat /proc/sys/kernel/tainted)"
echo "PSL-MODTEST oops=$(dmesg | grep -c 'Internal error\|Unable to handle kernel\|BUG:') cfi=$(dmesg | grep -c 'CFI failure') badver=$(dmesg | grep -c 'disagrees about version') unknown=$(dmesg | grep -c 'Unknown symbol') vermagic=$(dmesg | grep -c 'version magic') layout=$(dmesg | grep -c 'struct module')"
dmesg | grep -E "Unknown symbol|disagrees about version|CFI failure|version magic|Internal error|Unable to handle|Exec format|invalid module format" | sed 's/^\[[^]]*\] *//' | sort | uniq -c | sort -rn | head -60 | sed 's/^/PSL-DMESG /'
echo "PSL-MODTEST done"
poweroff -f
I
chmod 755 $W/rd/init
(cd $W/rd && find . | LC_ALL=C sort | cpio -o -H newc --quiet) > $W/rd.cpio
echo "initramfs: $(du -h $W/rd.cpio | cut -f1)，模块 $(find $W/rd/m -name '*.ko' | wc -l) 个"
run() {  # $1=标签 $2=内核
  echo "== $1: $(sha256sum $2 | cut -c1-16) $2"
  timeout 2400 qemu-system-aarch64 -M virt,gic-version=3 -cpu max -smp 4 -m 4096 -nodefaults -display none -serial stdio -no-reboot \
    -kernel $2 -initrd $W/rd.cpio -append "console=ttyAMA0 loglevel=4 panic=-1" < /dev/null 2>&1 | tr -d '\r' > /logs/stock-modules-$1.log
  echo "   qemu rc=${PIPESTATUS[0]}"; grep -E "PSL-MODTEST (begin|summary|oops|done)|Kernel panic" /logs/stock-modules-$1.log | sed 's/^/   /'
}
run stock /fw/boot/kernel
run "$V" /kern/Image
# 逐模块比较（去掉 printk 时间戳和 fail 后面随地址变化的文字）
norm() { grep -o 'PSL-MOD [a-z].*' "$1" | sed -E 's/(fail [^:]*):.*/\1/' | LC_ALL=C sort; }
norm /logs/stock-modules-stock.log > $W/a; norm /logs/stock-modules-$V.log > $W/b
{ echo "原厂 Image：$(grep -c . $W/a) 条结果（$(grep -c '^PSL-MOD ok' $W/a) ok，$(grep -c '^PSL-MOD fail' $W/a) fail）"
  echo "自编 $V：$(grep -c . $W/b) 条结果（$(grep -c '^PSL-MOD ok' $W/b) ok，$(grep -c '^PSL-MOD fail' $W/b) fail）"
  if diff $W/a $W/b > $W/d; then echo "RESULT: IDENTICAL（每个模块在两个内核上的加载结果相同）"
  else echo "RESULT: DIFFERENT（$(grep -c '^[<>]' $W/d) 行不同；< 原厂 Image，> 自编内核）"; cat $W/d; fi
  for k in stock $V; do echo "-- $k: $(grep -o 'PSL-MODTEST summary.*' /logs/stock-modules-$k.log) $(grep -o 'PSL-MODTEST oops.*' /logs/stock-modules-$k.log)"; done
} | tee /logs/stock-modules-compare.txt
grep -q "RESULT: IDENTICAL" /logs/stock-modules-compare.txt
