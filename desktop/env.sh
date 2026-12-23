# shellcheck shell=bash
# desktop/ 下所有脚本的公共环境（被 source）。
# 本文件里的变量给 source 它的脚本用，在这里看起来没用到
# shellcheck disable=SC2034
set -euo pipefail
DESK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
: "${PSL_WORK:=$(cd "$DESK_DIR/.." && pwd -P)}"
STAGEA_DIR="$PSL_WORK/stageA"          # 只读引用：锁定的同步数据库、包缓存、initramfs
COMP_DIR="$PSL_WORK/compositor"        # 只读引用：测试内核、图形会话的测试 rootfs（本目录在它上面再叠一层）
CACHE_DIR="$DESK_DIR/cache"; OUT_DIR="$DESK_DIR/out"; LOG_DIR="$DESK_DIR/logs"
mkdir -p "$CACHE_DIR" "$OUT_DIR" "$LOG_DIR"

# docker：只含 {} 的 config.json（避免 macOS 钥匙串弹窗）。可用环境变量 DOCKER_CONFIG 指到别处
if [ -z "${DOCKER_CONFIG:-}" ]; then
  export DOCKER_CONFIG="$CACHE_DIR/dockercfg"
  mkdir -p "$DOCKER_CONFIG"; [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
fi
: "${DOCKER_PLATFORM:=linux/arm64}"
: "${JOBS:=3}"                          # 并行度上限（机器上还有别的任务）
TOOLS_IMAGE=psl-desktop-tools:2         # docker/Dockerfile：QEMU + 检查脚本用的 python + 录制用的 C 编译器
NAME_PREFIX=psl-desktop                 # 本目录起的容器都用这个前缀

# 构建和测试的后端（M5.8）：builder（默认）= 构建和“容器回归”在 Builder VM 里（SDK 根上的一次性 chroot，psl builder sdk-run），
# QEMU 场景、检查器和录制生成直接在 Mac 上运行（Homebrew qemu-system-aarch64 仍是 TCG；python 只用标准库）；
# docker = 原来的容器路径。
: "${PSL_BUILD_BACKEND:=builder}"
PSL_BIN="$PSL_WORK/devtools/bin/psl"
# builder_run [psl builder sdk-run 的选项…] -- 命令…：在 Builder VM 的一次性 chroot 里运行（虚拟机没开时自动开、用完关）
builder_run() { "$PSL_BIN" builder sdk-run "$@"; }
HOST_PYTHON=${PSL_HOST_PYTHON:-python3}
log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
die() { log "错误: $*"; exit 1; }
# 起重任务前看一眼负载：1 分钟负载高于 MAX_LOAD 就等（最多 WAIT_LOAD_S 秒）
wait_load() {
  local max=${MAX_LOAD:-14} t=0 l
  while :; do
    l=$(uptime | sed -E 's/.*load averages?: *([0-9.]+).*/\1/')
    awk -v l="$l" -v m="$max" 'BEGIN{exit !(l<m)}' && return 0
    [ "$t" -ge "${WAIT_LOAD_S:-1800}" ] && { log "负载 ${l} 仍高于 ${max}，继续执行"; return 0; }
    [ $((t % 120)) = 0 ] && log "负载 ${l} > ${max}，等待…"
    sleep 20; t=$((t+20))
  done
}
case "$PSL_BUILD_BACKEND" in builder|docker) ;; *) die "PSL_BUILD_BACKEND=${PSL_BUILD_BACKEND}：只能是 builder 或 docker";; esac
tools_image() {
  docker image inspect "$TOOLS_IMAGE" >/dev/null 2>&1 || \
    docker build --platform "$DOCKER_PLATFORM" -t "$TOOLS_IMAGE" "$DESK_DIR/docker" >&2
}
host_image() {   # stageA 的 Arch Linux ARM 宿主镜像（pacman、挂载 ext4）
  local img; img=$(docker images psl-alarm-host --format '{{.Repository}}:{{.Tag}}' | head -1)
  [ -n "$img" ] || die "没有 psl-alarm-host 镜像：先构建 stageA"
  echo "$img"
}
# 图形会话的测试 rootfs（compositor 的产物，只读）。它由别的会话重建，发布时是整文件替换
base_rootfs() {
  local f="$COMP_DIR/out/rootfs/psl-compositor-rootfs-aarch64.ext4"
  [ -f "$f" ] && [ -f "$COMP_DIR/out/rootfs/packages.manifest" ] || die "缺少 compositor 的测试 rootfs：先在 compositor 里 ./run-all.sh"
  echo "$f"
}
