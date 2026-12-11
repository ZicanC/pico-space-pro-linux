# shellcheck shell=bash
# hybris/ 下所有脚本的公共环境（用 bash source）。
set -euo pipefail

HYBRIS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
: "${PSL_FW_VERSION:=6.3.1-b19307}"
: "${PSL_WORK:=$(cd "$HYBRIS_DIR/.." && pwd)}"
# 原厂文件：只在运行时按路径只读引用，不复制进源码目录
: "${PSL_FS_DIR:=/Volumes/psl-casefs/$PSL_FW_VERSION/fs}"            # 解开的 system/vendor/odm…
: "${PSL_APEX_DIR:=/Volumes/psl-casefs/$PSL_FW_VERSION/apex}"        # 解开的 com.android.runtime
: "${PSL_IMAGES_DIR:=$PSL_WORK/$PSL_FW_VERSION/images}"              # vendor.img / odm.img（erofs）
# 其他会话的产物（只读）
: "${PSL_ROOTFS_EROFS:=$PSL_WORK/stageA/out/rootfs/psl-rootfs-aarch64.erofs}"
: "${PSL_TEST_KERNEL_DIR:=$PSL_WORK/stageA/out/test-kernel}"         # 主线 6.12.58，配置对齐原厂 GKI
: "${PSL_SDK_IMAGE:=psl-sdk:latest}"                                 # devtools 的 Arch Linux ARM 构建镜像

: "${CACHE_DIR:=$HYBRIS_DIR/cache}"   # 下载物（AOSP 头文件来源、libhybris 源码）
: "${OUT_DIR:=$HYBRIS_DIR/out}"       # 构建产物；可能含由原厂文件生成的内容，不分发
: "${LOG_DIR:=$HYBRIS_DIR/logs}"      # 文本日志
mkdir -p "$CACHE_DIR" "$OUT_DIR" "$LOG_DIR"

# docker：用只含 {} 的 config.json，避免 macOS 钥匙串弹窗
if [ -z "${DOCKER_CONFIG:-}" ]; then
  export DOCKER_CONFIG="$CACHE_DIR/dockercfg"
  mkdir -p "$DOCKER_CONFIG"
  [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
fi
: "${DOCKER_PLATFORM:=linux/arm64}"
: "${TOOLS_IMAGE:=psl-hybris-tools:1}"   # docker/Dockerfile.tools：QEMU、erofs-utils、busybox
: "${JOBS:=4}"
: "${SOURCE_DATE_EPOCH:=1765411200}"     # 2025-12-11T00:00:00Z，固定时间戳
export SOURCE_DATE_EPOCH

# 版本锁定
: "${AOSP_TAG:=android-16.0.0_r1}"
: "${LIBHYBRIS_COMMIT:=7079712a42ea2754adf747e70c6cc75764c8596e}"   # libhybris/libhybris master，2026-06-24

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
die() { log "错误: $*"; exit 1; }

ensure_tools_image() {
  docker image inspect "$TOOLS_IMAGE" >/dev/null 2>&1 && return 0
  log "构建 $TOOLS_IMAGE"
  docker build --platform "$DOCKER_PLATFORM" -t "$TOOLS_IMAGE" -f "$HYBRIS_DIR/docker/Dockerfile.tools" "$HYBRIS_DIR/docker"
}

# sdkrun [docker 参数…] -- 命令…   在 Arch Linux ARM 构建镜像里运行，hybris/ 挂在 /hybris
sdkrun() {
  local extra=()
  while [ $# -gt 0 ] && [ "$1" != "--" ]; do extra+=("$1"); shift; done
  [ "${1:-}" = "--" ] && shift
  docker run --rm --platform "$DOCKER_PLATFORM" \
    -v "$HYBRIS_DIR:/hybris" \
    -e JOBS="$JOBS" -e SOURCE_DATE_EPOCH="$SOURCE_DATE_EPOCH" \
    -e AOSP_TAG="$AOSP_TAG" -e LIBHYBRIS_COMMIT="$LIBHYBRIS_COMMIT" \
    ${extra[@]+"${extra[@]}"} "$PSL_SDK_IMAGE" "$@"
}

# toolsrun [docker 参数…] -- 命令…   在工具镜像里运行
toolsrun() {
  local extra=()
  while [ $# -gt 0 ] && [ "$1" != "--" ]; do extra+=("$1"); shift; done
  [ "${1:-}" = "--" ] && shift
  ensure_tools_image
  docker run --rm --platform "$DOCKER_PLATFORM" \
    -v "$HYBRIS_DIR:/hybris" \
    -e SOURCE_DATE_EPOCH="$SOURCE_DATE_EPOCH" \
    ${extra[@]+"${extra[@]}"} "$TOOLS_IMAGE" "$@"
}

# 原厂文件树的只读挂载参数（容器内路径 /stock/...）
stock_mounts() {
  printf '%s\n' -v "$PSL_FS_DIR:/stock/fs:ro" -v "$PSL_APEX_DIR:/stock/apex:ro"
}
