#!/usr/bin/env bash
# 把本地 work 目录里的工作成果同步进仓库（可重复运行）。
#
# 入库：自己写的笔记、脚本、源码、测试、文档、验证日志。
# 不入库：原厂固件与提取物、原厂二进制及其反汇编/调试信息、构建产物与缓存、
#         上游项目的原样拷贝（Monado 源码树、AOSP avb/mkbootimg）。规则见 SECURITY.md。
#
# 用法：tools/sync-work.sh [--dry-run] [work 子目录...]
#   不给子目录时同步全部；给了就只同步列出的（如 hybris stageA）。
#   WORK 默认 ~/Documents/GitHub/pico-space-linux-work.nosync
set -euo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
WORK=${WORK:-$HOME/Documents/GitHub/pico-space-linux-work.nosync}
DRY=()
[ "${1:-}" = "--dry-run" ] && { DRY=(--dry-run); shift; }
ONLY=("$@")

[ -d "$WORK" ] || { echo "找不到 WORK=$WORK" >&2; exit 1; }

# 所有目标共用的排除规则
COMMON=(
  --exclude='.DS_Store' --exclude='__pycache__/' --exclude='*.pyc' --exclude='.git/'
  --exclude='out/' --exclude='cache/' --exclude='build/' --exclude='build-*/'
  # 原厂二进制、镜像及其派生物
  --exclude='*.so' --exclude='*.so.*' --exclude='*.ko' --exclude='*.debug' --exclude='*.debugdata*'
  --exclude='*.img' --exclude='*.bin' --exclude='*.mbn' --exclude='*.elf' --exclude='*.apk'
  --exclude='*.dtb' --exclude='*.dtbo' --exclude='*.zip' --exclude='*.cpio' --exclude='*.cpio.*'
  --exclude='*.ext4' --exclude='*.erofs' --exclude='*.qcow2' --exclude='*.raw' --exclude='*.sparseimage'
  --exclude='*.lz4' --exclude='*.xz' --exclude='*.gz' --exclude='*.zst' --exclude='*.tar'
  # 机器生成的反汇编（原厂代码的另一种形式；需要时用 re/ 里的脚本从固件重新生成）
  --exclude='*.s' --exclude='*.S.dump'
  # 密钥（测试用的一次性密钥也不入库）
  --exclude='id_*' --exclude='*.pem' --exclude='*.key' --exclude='*.p12'
)

sync() {  # sync <work 子目录> <仓库目标> [额外规则...]
  local src=$1 dst=$2; shift 2
  if [ ${#ONLY[@]} -gt 0 ]; then
    local hit=0 o; for o in "${ONLY[@]}"; do [ "$o" = "$src" ] && hit=1; done
    [ $hit = 1 ] || return 0
  fi
  [ -d "$WORK/$src" ] || { echo "跳过（不存在）：$src"; return; }
  mkdir -p "$REPO/$dst"
  rsync -a --delete --prune-empty-dirs ${DRY[@]+"${DRY[@]}"} "${COMMON[@]}" "$@" \
    "$WORK/$src/" "$REPO/$dst/"
  echo "同步：$src → $dst"
}

# 逆向笔记与脚本：只要文字（笔记、脚本、交叉引用表）
sync re           research/reverse-engineering \
  --exclude='apk/' --exclude='parts/dcp/image/' \
  --include='*/' --include='*.md' --include='*.py' --include='*.sh' --include='*.txt' --include='*.funcs' --exclude='*'
sync pico-copro   lib/pico-copro
sync monado-pico  monado/pico-swan --exclude='/monado/'   # 上游 Monado 源码树由 apply-patch.sh 按固定提交获取
sync stageA       stages/stageA
# 阶段 B 在 main 上只留链路要用的（模拟 Vivian + 配置 a）；自写驱动和三配置对照在分支 later/stage-b-c。
# 日志不整目录同步（中间日志很多）：只更新 final-* 和 chain-only*，已入库的旧日志不删。
sync stageb-qemu  stages/stageB --exclude='/logs/'
want_b=0; [ ${#ONLY[@]} -eq 0 ] && want_b=1
for o in ${ONLY[@]+"${ONLY[@]}"}; do [ "$o" = stageb-qemu ] && want_b=1; done
if [ $want_b = 1 ] && [ -d "$WORK/stageb-qemu/logs" ]; then
  rsync -a ${DRY[@]+"${DRY[@]}"} --exclude='*.tmp' --include='final-*' --include='chain-only*' --exclude='*' \
    "$WORK/stageb-qemu/logs/" "$REPO/stages/stageB/logs/"
fi
sync devtools     devtools
# A3：日志里只收测试结果、汇总和审计表；原厂属性转储、内核日志、带本机路径的控制台输出不收
sync hybris       stages/hybris \
  --exclude='/logs/*.out' --exclude='/logs/getprop.txt' --exclude='/logs/init-kmsg.txt' --exclude='/logs/dmesg-*' \
  --exclude='/logs/logcat-tail.txt' --exclude='/logs/build-try.log' --exclude='/logs/build-packages-repro.log' \
  --exclude='/logs/repro.diff' --exclude='/logs/stock-images.log'
# A5：合成器与显示链路（sway 会话、Monado 显示输出补丁、QEMU 出图测试）
sync compositor   compositor
# 自编内核摸底（阶段 C）不在 main 上：归档在分支 later/stage-b-c 的 stages/kernel/
