# shellcheck shell=bash
# compositor/ 下所有脚本的公共环境（被 source）。
# 本文件里的变量给 source 它的脚本用，在这里看起来没用到
# shellcheck disable=SC2034
set -euo pipefail
COMP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
: "${PSL_WORK:=$(cd "$COMP_DIR/.." && pwd -P)}"
STAGEA_DIR="$PSL_WORK/stageA"          # 只读引用：rootfs、initramfs、内核源码缓存、gki-like.fragment
MONADO_PICO_DIR="$PSL_WORK/monado-pico" # 只读引用：Monado v25.1.0 + pico_swan、copro-sim
PICO_COPRO_DIR="$PSL_WORK/pico-copro"   # 只读引用
CACHE_DIR="$COMP_DIR/cache"; OUT_DIR="$COMP_DIR/out"; LOG_DIR="$COMP_DIR/logs"
mkdir -p "$CACHE_DIR" "$OUT_DIR" "$LOG_DIR"

# docker：只含 {} 的 config.json（避免 macOS 钥匙串弹窗）。可用环境变量 DOCKER_CONFIG 指到别处
if [ -z "${DOCKER_CONFIG:-}" ]; then
  export DOCKER_CONFIG="$CACHE_DIR/dockercfg"
  mkdir -p "$DOCKER_CONFIG"; [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
fi
: "${DOCKER_PLATFORM:=linux/arm64}"
: "${JOBS:=3}"                          # 并行度上限（机器上还有别的任务）
TOOLS_IMAGE=psl-compositor-tools:1      # docker/Dockerfile：内核编译 + QEMU + 镜像工具
KBUILD_VOLUME=psl-compositor-kbuild     # 测试内核的构建树

# 构建和测试的后端（M5.8）：builder（默认）= 构建在 Builder VM 里（SDK 根上的一次性 chroot，psl builder sdk-run），
# QEMU 回归用 Mac 上原生的 QEMU（Homebrew qemu-system-aarch64，仍是 TCG）；docker = 原来的容器路径。
: "${PSL_BUILD_BACKEND:=builder}"
PSL_BIN="$PSL_WORK/devtools/bin/psl"
# builder_run [psl builder sdk-run 的选项…] -- 命令…：在 Builder VM 的一次性 chroot 里运行（虚拟机没开时自动开、用完关）
builder_run() { "$PSL_BIN" builder sdk-run "$@"; }
# 宿主上运行 QEMU 和检查器用的 python（检查器只用标准库）；QEMU 默认是 PATH 里的 qemu-system-aarch64（PSL_QEMU 可改）
HOST_PYTHON=${PSL_HOST_PYTHON:-python3}
log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
die() { log "错误: $*"; exit 1; }
# 起重任务前看一眼负载：1 分钟负载高于 MAX_LOAD 就等（最多 WAIT_LOAD_S 秒）
wait_load() {
  local max=${MAX_LOAD:-14} t=0 l
  while :; do
    l=$(uptime | sed -E 's/.*load averages?: *([0-9.]+).*/\1/')
    awk -v l="$l" -v m="$max" 'BEGIN{exit !(l<m)}' && return 0
    [ "$t" -ge "${WAIT_LOAD_S:-1800}" ] && { log "负载 $l 仍高于 ${max}，继续执行"; return 0; }
    [ $((t % 120)) = 0 ] && log "负载 $l > ${max}，等待…"
    sleep 20; t=$((t+20))
  done
}
check_backend() {
  case "$PSL_BUILD_BACKEND" in builder|docker) ;; *) die "PSL_BUILD_BACKEND=${PSL_BUILD_BACKEND}：只能是 builder 或 docker";; esac
}
check_backend
tools_image() {
  docker image inspect "$TOOLS_IMAGE" >/dev/null 2>&1 || \
    docker build --platform "$DOCKER_PLATFORM" -t "$TOOLS_IMAGE" "$COMP_DIR/docker" >&2
}
