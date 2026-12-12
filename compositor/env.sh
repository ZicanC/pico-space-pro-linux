# shellcheck shell=bash
# compositor/ 下所有脚本的公共环境（被 source）。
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
tools_image() {
  docker image inspect "$TOOLS_IMAGE" >/dev/null 2>&1 || \
    docker build --platform "$DOCKER_PLATFORM" -t "$TOOLS_IMAGE" "$COMP_DIR/docker" >&2
}
