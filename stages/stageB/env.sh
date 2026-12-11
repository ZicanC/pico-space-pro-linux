# shellcheck shell=bash
# 阶段 B（QEMU 仿真）脚本的公共环境。被 qemu/、stock/、kernel/、drivers/、difftest/ 下的脚本 source。
set -euo pipefail

STAGEB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# 原厂提取物的位置：只在构建/运行时按路径引用，绝不复制进可分发的目录
: "${PSL_FW_VERSION:=6.3.1-b19307}"
: "${PSL_WORK:=$(cd "$STAGEB_DIR/.." && pwd)}"
: "${PSL_BOOT_DIR:=$PSL_WORK/$PSL_FW_VERSION/boot}"          # 解包后的 boot/init_boot/vendor_boot（boot/kernel = 原厂 GKI Image）
: "${PSL_IMAGES_DIR:=$PSL_WORK/$PSL_FW_VERSION/images}"
: "${PSL_DT_DIR:=$PSL_WORK/$PSL_FW_VERSION/dt}"
: "${PSL_FS_DIR:=/Volumes/psl-casefs/$PSL_FW_VERSION/fs}"    # vendor_dlkm、system_dlkm 等
: "${PSL_KERNEL_TARBALL:=$PSL_WORK/stageA/cache/kernel/linux-6.12.58.tar.xz}"   # 复用阶段 A 已下载并验签的主线源码
: "${PSL_KERNEL_TARSIGN:=$PSL_WORK/stageA/cache/kernel/linux-6.12.58.tar.sign}"

: "${CACHE_DIR:=$STAGEB_DIR/cache}"     # 下载物（QEMU / ACK 源码包）
: "${OUT_DIR:=$STAGEB_DIR/out}"         # 构建产物（可能含由原厂文件生成的内容：不分发）
: "${LOG_DIR:=$STAGEB_DIR/logs}"        # 作为证据保留的文本日志
mkdir -p "$CACHE_DIR" "$OUT_DIR" "$LOG_DIR"

# docker：用只含 {} 的 config.json，避免 macOS 钥匙串弹窗
if [ -z "${DOCKER_CONFIG:-}" ]; then
  export DOCKER_CONFIG="$CACHE_DIR/dockercfg"
  mkdir -p "$DOCKER_CONFIG"
  [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
fi
: "${DOCKER_PLATFORM:=linux/arm64}"
: "${BASE_IMAGE:=psl-stageb-base:1}"    # docker/Dockerfile.base
: "${JOBS:=4}"                          # Docker VM 只有 10 核 / 7.75 GiB，且与其他会话共用（用 bash 而不是 zsh source 本文件）

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
die() { log "错误: $*"; exit 1; }

# 构建公共镜像（幂等）
ensure_base_image() {
  docker image inspect "$BASE_IMAGE" >/dev/null 2>&1 && return 0
  log "构建 $BASE_IMAGE"
  docker build --platform "$DOCKER_PLATFORM" -t "$BASE_IMAGE" -f "$STAGEB_DIR/docker/Dockerfile.base" "$STAGEB_DIR/docker"
}

# drun [docker run 额外参数…] -- 命令…   在公共镜像里运行；stageb-qemu 挂在 /stageb，原厂提取物只读挂载
drun() {
  local extra=()
  while [ $# -gt 0 ] && [ "$1" != "--" ]; do extra+=("$1"); shift; done
  [ "${1:-}" = "--" ] && shift
  docker run --rm --platform "$DOCKER_PLATFORM" \
    -v "$STAGEB_DIR:/stageb" \
    -v "$PSL_WORK/$PSL_FW_VERSION:/fw:ro" \
    -v "$PSL_FS_DIR:/fwfs:ro" \
    -v "$PSL_WORK/re:/re:ro" \
    -v "$(dirname "$PSL_KERNEL_TARBALL"):/kcache:ro" \
    -e JOBS="$JOBS" \
    ${extra[@]+"${extra[@]}"} "$BASE_IMAGE" "$@"
}
