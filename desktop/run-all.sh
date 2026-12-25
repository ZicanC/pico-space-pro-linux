#!/usr/bin/env bash
# 一条命令重建并重跑 desktop/ 的全部验证。日志在 logs/，汇总在 logs/run-all.summary（末尾 PASS / FAIL）。
#   ./run-all.sh            输入没变的构建步骤跳过（包、rootfs），验证步骤总是重跑
#   ./run-all.sh --force    构建步骤也全部重做
#   ./run-all.sh --list     只列出步骤
#   STEPS="名字…" ./run-all.sh   只跑其中几步（名字见 --list；汇总在 logs/run-all.partial.summary）
# 前提（只读引用，本脚本不改它们）：compositor 已跑通（out/kernel/Image、out/rootfs 的测试 rootfs、out/repo 的 monado-pico），
# stageA 的 initramfs、锁定的同步数据库和 psl-alarm-host 镜像，devtools 的 psl-sdk:latest 镜像和 psl-copro-sim 包，
# simulator 的 psl-sim 和 backend 头文件，monado-pico/sim 的源码（回放版 copro-sim 从它编译）。
# 资源：同一时间只起一个重的容器 / 一个 QEMU；每个重步骤前负载高于 MAX_LOAD（默认 14）就等。
# 后端（M5.8，PSL_BUILD_BACKEND）：builder（默认）= 包、rootfs 和容器回归在 Builder VM 的 SDK 根里（psl builder sdk-run），
# QEMU 场景、检查器、录制生成直接在 Mac 上运行（Homebrew qemu-system-aarch64，TCG）；docker = 原来的容器路径。判据相同。
# 步骤：shell-unit、container-parts、container-around、container-shell、qemu-shell 是外壳的（docs/05-shell.md），container-layers 只测运行时怎样画图层，
# 不启动桌面；其余到 qemu-replay 是第一、二阶段的，
# container-mr、qemu-replay-lease、qemu-mr、qemu-mr-lease 是第三阶段加的。
# QEMU 场景很慢（软件渲染，一帧要十几秒到一分多钟）：qemu-shell 将近一小时，两个回放各一刻多钟；container-parts 约半小时。整轮要两个半小时左右。
source "$(dirname "$0")/env.sh"
FORCE=; LIST=0
for a in "$@"; do case "$a" in --force) FORCE=--force;; --list) LIST=1;; *) die "未知参数 $a";; esac; done
ALL="static selftest shell-unit pkgs rootfs recordings container container-replay container-mr container-layers container-parts container-around container-shell qemu-window qemu-lease qemu-replay qemu-shell qemu-replay-lease qemu-mr qemu-mr-lease"
title() {
  case "$1" in
    static) echo "静态检查" ;;
    selftest) echo "检查器自测（投影检查能判错）" ;;
    shell-unit) echo "外壳的单元测试（规则、协议、演练）" ;;
    pkgs) echo "软件包（psl-desktop、psl-desktop-tests）" ;;
    recordings) echo "录制（psl-sim 生成 desk-drag、shell-tour、walk-away）" ;;
    container-replay) echo "容器回放（录制驱动头、注视、手、手柄）" ;;
    qemu-replay) echo "QEMU：desktop-replay（回放，窗口上屏）" ;;
    qemu-shell) echo "QEMU：desktop-shell（外壳，窗口上屏）" ;;
    qemu-replay-lease) echo "QEMU：desktop-replay-lease（回放，DRM 租约）" ;;
    container-mr) echo "容器 MR 桌面（双倍宽链路帧，Alpha 混合）" ;;
    container-layers) echo "容器里的图层（运行时画的和规范比）" ;;
    container-parts) echo "外壳的面板（离线画图，替身驱动）" ;;
    container-around) echo "容器里的环境和安全圈（透视输出，人走开）" ;;
    container-shell) echo "容器外壳场景（看和捏）" ;;
    qemu-mr) echo "QEMU：desktop-mr（MR 桌面，窗口上屏）" ;;
    qemu-mr-lease) echo "QEMU：desktop-mr-lease（MR 桌面，DRM 租约）" ;;
    rootfs) echo "rootfs（图形会话的测试 rootfs + 三个应用）" ;;
    container) echo "容器回归（headless 会话，原生速度）" ;;
    qemu-window) echo "QEMU：desktop-window（窗口上屏）" ;;
    qemu-lease) echo "QEMU：desktop-lease（DRM 租约）" ;;
    *) die "未知步骤 $1" ;;
  esac
}
if [ "$LIST" = 1 ]; then for s in $ALL; do printf '%-18s %s\n' "$s" "$(title "$s")"; done; exit 0; fi
# 只跑其中几步时汇总写到另一个文件，不覆盖完整一轮的汇总
if [ -n "${STEPS:-}" ]; then SUM="$LOG_DIR/run-all.partial.summary"; else SUM="$LOG_DIR/run-all.summary"; fi
: > "$SUM"
T0=$(date +%s); FAILS=0
# step <日志文件名> <命令…>
step() {
  local name=$1 logf="$LOG_DIR/$2" t rc; shift 2
  log "== $name"
  t=$(date +%s); set +e
  "$@" > "$logf" 2>&1; rc=$?
  set -e
  if [ $rc = 0 ]; then printf 'PASS  %-44s %5ds  logs/%s\n' "$name" $(( $(date +%s) - t )) "$(basename "$logf")" | tee -a "$SUM"
  else printf 'FAIL  %-44s %5ds  logs/%s（退出码 %d）\n' "$name" $(( $(date +%s) - t )) "$(basename "$logf")" $rc | tee -a "$SUM"; FAILS=$((FAILS+1)); fi
  return 0
}
selftest() {
  if [ "$PSL_BUILD_BACKEND" != docker ]; then   # 检查器只用 python 标准库：宿主上直接跑
    "$HOST_PYTHON" -B "$DESK_DIR/tests/in-container/checks.py" --selftest; return
  fi
  tools_image
  docker run --rm --name "$NAME_PREFIX-selftest" --platform "$DOCKER_PLATFORM" -v "$DESK_DIR/tests/in-container:/t:ro" -v "$DESK_DIR/tests/shell:/shell:ro" \
    "$TOOLS_IMAGE" python3 -B /t/checks.py --selftest
}
static_checks() {   # 不需要容器的检查：脚本语法、锁文件覆盖包清单、源码目录里没有二进制文件、宿主脚本里变量后面不紧跟中文
  local f rc=0 n=0
  for f in "$DESK_DIR"/run-all.sh "$DESK_DIR"/env.sh "$DESK_DIR"/*/*.sh "$DESK_DIR"/*/in-container/*.sh "$DESK_DIR"/tests/guest/*.sh "$DESK_DIR"/tests/shell/*.sh \
           "$DESK_DIR"/pkgs/psl-desktop/psl-desktopctl "$DESK_DIR"/pkgs/psl-desktop/psl-desktop-session "$DESK_DIR"/pkgs/psl-desktop/psl-launcher-menu \
           "$DESK_DIR"/pkgs/psl-desktop/psl-settings-menu "$DESK_DIR"/pkgs/psl-desktop/psl-notify-hook "$DESK_DIR"/pkgs/psl-desktop/settings.sh \
           "$DESK_DIR"/pkgs/psl-desktop/displays.sh "$DESK_DIR"/pkgs/psl-desktop/psl-app-run "$DESK_DIR"/pkgs/psl-desktop/psl-browser \
           "$DESK_DIR"/pkgs/psl-desktop/psl-terminal \
           "$DESK_DIR"/pkgs/psl-desktop/check-layout.sh "$DESK_DIR"/pkgs/psl-desktop/check-settings.sh "$DESK_DIR"/pkgs/psl-desktop/check-shell.sh \
           "$DESK_DIR"/pkgs/psl-desktop/PKGBUILD "$DESK_DIR"/pkgs/psl-desktop-tests/PKGBUILD; do
    bash -n "$f" || { echo "语法错误：$f"; rc=1; }; n=$((n+1))
  done
  echo "bash -n：${n} 个脚本"
  for p in $(sed -e 's/#.*//' "$DESK_DIR/rootfs/packages.apps.txt" | xargs); do
    grep -q "^apps [a-z]* $p " "$DESK_DIR/rootfs/packages.lock" || { echo "packages.apps.txt 里的 $p 不在锁文件里（要 relock）"; rc=1; }
  done
  echo "锁文件：$(grep -c '^apps ' "$DESK_DIR/rootfs/packages.lock") 个包，顶层 $(sed -e 's/#.*//' "$DESK_DIR/rootfs/packages.apps.txt" | xargs)"
  # 在宿主上运行的脚本：变量后面紧跟中文字符时必须写成 ${VAR}（macOS 的 bash 3.2 在 UTF-8 环境下会把中文读进变量名）
  local bad; bad=$(python3 -c '
import re, sys
for path in sys.argv[1:]:
    for n, line in enumerate(open(path, "rb"), 1):
        if re.search(rb"\$[A-Za-z_][A-Za-z0-9_]*[\x80-\xff]", line):
            print("%s:%d: %s" % (path, n, line.decode("utf-8", "replace").strip()))
' "$DESK_DIR"/run-all.sh "$DESK_DIR"/env.sh "$DESK_DIR"/tests/*.sh "$DESK_DIR"/tests/shell/*.sh "$DESK_DIR"/pkgs/*.sh "$DESK_DIR"/rootfs/*.sh)
  [ -z "$bad" ] || { echo "变量后面紧跟中文字符："; echo "$bad"; rc=1; }
  echo "宿主脚本里没有 \$VAR 后面紧跟中文字符的写法"
  local bins; bins=$(cd "$DESK_DIR" && find . \( -path ./out -o -path ./cache -o -path ./logs -o -name __pycache__ \) -prune -o -type f -print0 | xargs -0 file | grep -vE 'text|JSON|empty' || true)
  [ -z "$bins" ] || { echo "源码目录里有非文本文件："; echo "$bins"; rc=1; }
  echo "源码目录里没有二进制文件"
  return $rc
}
run() {
  case "$1" in
    static) step "$(title "$1")" static-checks.log static_checks ;;
    selftest) step "$(title "$1")" checker-selftest.log selftest ;;
    shell-unit) step "$(title "$1")" shell-unit.log "$DESK_DIR/tests/shell/run.sh" ;;
    pkgs) step "$(title "$1")" pkg-build.log "$DESK_DIR/pkgs/build-pkgs.sh" $FORCE ;;
    rootfs) step "$(title "$1")" rootfs-build.log "$DESK_DIR/rootfs/build-rootfs.sh" $FORCE ;;
    recordings) step "$(title "$1")" make-recordings.log "$DESK_DIR/tests/make-recordings.sh" ;;
    container) step "$(title "$1")" run-container.log "$DESK_DIR/tests/run-container.sh" ;;
    container-replay) step "$(title "$1")" run-container-replay.log "$DESK_DIR/tests/run-container.sh" replay ;;
    qemu-replay) step "$(title "$1")" run-qemu-desktop-replay.log "$DESK_DIR/tests/run-qemu.sh" desktop-replay ;;
    qemu-shell) step "$(title "$1")" run-qemu-desktop-shell.log "$DESK_DIR/tests/run-qemu.sh" desktop-shell ;;
    qemu-replay-lease) step "$(title "$1")" run-qemu-desktop-replay-lease.log "$DESK_DIR/tests/run-qemu.sh" desktop-replay-lease ;;
    container-mr) step "$(title "$1")" run-container-mr.log "$DESK_DIR/tests/run-container.sh" mr ;;
    container-layers) step "$(title "$1")" run-container-layers.log "$DESK_DIR/tests/run-container.sh" layers ;;
    container-parts) step "$(title "$1")" run-container-parts.log "$DESK_DIR/tests/run-container.sh" parts ;;
    container-around) step "$(title "$1")" run-container-around.log "$DESK_DIR/tests/run-container.sh" around ;;
    container-shell) step "$(title "$1")" run-container-shell.log "$DESK_DIR/tests/run-container.sh" shell ;;
    qemu-mr) step "$(title "$1")" run-qemu-desktop-mr.log "$DESK_DIR/tests/run-qemu.sh" desktop-mr ;;
    qemu-mr-lease) step "$(title "$1")" run-qemu-desktop-mr-lease.log "$DESK_DIR/tests/run-qemu.sh" desktop-mr-lease ;;
    qemu-window) step "$(title "$1")" run-qemu-desktop-window.log "$DESK_DIR/tests/run-qemu.sh" desktop-window ;;
    qemu-lease) step "$(title "$1")" run-qemu-desktop-lease.log "$DESK_DIR/tests/run-qemu.sh" desktop-lease ;;
  esac
}
for s in ${STEPS:-$ALL}; do title "$s" >/dev/null; run "$s"; done
{
  echo "---"
  for sc in container container-replay container-mr container-layers container-parts container-around container-shell desktop-window desktop-lease desktop-replay desktop-shell desktop-replay-lease desktop-mr desktop-mr-lease; do
    tail -n1 "$LOG_DIR/check-$sc.log" 2>/dev/null || echo "RESULT $sc 没有运行"
  done
  tail -n1 "$LOG_DIR/checker-selftest.log" 2>/dev/null || true   # 只跑其中几步时可能还没有
  echo "用时 $(( $(date +%s) - T0 )) 秒；磁盘：$(du -sh "$DESK_DIR" | cut -f1)（desktop/）"
  if [ $FAILS = 0 ]; then echo "总结：PASS（全部 $(grep -c '^PASS' "$SUM") 步通过）"; else echo "总结：FAIL（${FAILS} 步失败）"; fi
} | tee -a "$SUM"
[ $FAILS = 0 ]
