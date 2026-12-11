#!/bin/sh
# 用 initramfs /init 里真实的模块加载函数，对原厂模块目录做“干跑”：insmod 换成桩，
# 再用每个 .ko 自己的 modinfo depends= 字段（与 modules.dep 无关的事实来源）检查加载顺序。
#   /init.src : initramfs/src/init   /vr : vendor_ramdisk lib/modules   /fs : 原厂 fs（vendor_dlkm、system_dlkm）
set -u
apt-get update -qq >/dev/null 2>&1; DEBIAN_FRONTEND=noninteractive apt-get install -y -qq busybox-static kmod >/dev/null 2>&1
mkdir -p /run/psl/mod /sys_module
export R=/run/psl
cat > /tmp/drv.sh <<'X'
R=/run/psl; LOG=/tmp/init.log; MOD_OK=0; MOD_FAIL=0; MOD_SKIP=0; MOD_DEFER=0; uptime_s() { cut -d" " -f1 /proc/uptime; }
PSL_MODULES_DEFER="${PSL_MODULES_DEFER-copro_reset copro_boot}"
log() { echo "$*"; }; warn() { echo "WARN $*"; }; rescan() { :; }
X
# 取出 /init_functions 里“模块加载”一节的函数定义
sed -n '/^# ---------- 模块加载/,/^# ---------- 调试 shell/p' /init.src >> /tmp/drv.sh
cat >> /tmp/drv.sh <<'X'
# 桩：记录顺序；检查 depends= 里的每个模块都已“加载”
insmod() {
	n=$(modname "$1")
	for d in $(modinfo -F depends "$1" 2>/dev/null | tr ',' ' '); do
		d=${d//-/_}
		grep -qx "$d" /tmp/loaded || echo "ORDER-VIOLATION $n needs $d" >> /tmp/violations
	done
	echo "$n" >> /tmp/loaded; echo "$n" >> /tmp/order
	echo "$n 0 0 - Live 0x0" >> /tmp/procmodules
	return 0
}
: > /tmp/loaded; : > /tmp/order; : > /tmp/violations; : > /tmp/procmodules
mod_stage stage1 /vr modules.load /vr/modules.blocklist
mod_stage system_dlkm /fs/system_dlkm/lib/modules ALL /fs/vendor_dlkm/lib/modules/system_dlkm.modules.blocklist
mod_stage vendor_dlkm /fs/vendor_dlkm/lib/modules modules.load /fs/vendor_dlkm/lib/modules/modules.blocklist
X
# /proc/modules 与 /sys/module 指到桩数据
sed -i 's#/proc/modules#/tmp/procmodules#g; s#/sys/module/#/sys_module/#g' /tmp/drv.sh
t0=$(date +%s)
busybox sh /tmp/drv.sh
echo "耗时 $(( $(date +%s) - t0 ))s（容器内，含 modinfo 校验）"
echo "加载总数 $(wc -l < /tmp/order)，顺序违规 $(wc -l < /tmp/violations)"
head -20 /tmp/violations
echo "失败/缺失：$(grep -c '^fail\|^missing' $R/modules.log)"; grep '^fail\|^missing' $R/modules.log | sort | uniq -c | head -20
echo "blocklist 跳过：$(grep -c '^blocked' $R/modules.log)"
echo "暂缓（psl.modules_defer）：$(grep '^deferred' $R/modules.log | cut -d' ' -f2 | tr '\n' ' ')"
echo "因依赖暂缓模块而跳过：$(grep '^skipped' $R/modules.log | tr '\n' ';')"
echo "--- stage1 前 15 个："; head -15 /tmp/order | tr '\n' ' '; echo
cp /tmp/order /logs/stock-dryrun-order.txt; cp $R/modules.log /logs/stock-dryrun-modules.log
