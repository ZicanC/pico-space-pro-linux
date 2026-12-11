# shellcheck shell=bash
# 阶段 A 构建脚本的公共环境。被 rootfs/、initramfs/、kernel-test/ 下的脚本 source。
set -euo pipefail

# pwd -P：解析成真实路径（工作目录可能经软链接访问；docker 的 bind mount 用真实路径）
STAGEA_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
# 原厂提取物的位置（只在构建时引用，绝不复制进 git 仓库）
: "${PSL_FW_VERSION:=6.3.1-b19307}"
: "${PSL_WORK:=$(cd "$STAGEA_DIR/.." && pwd -P)}"
: "${PSL_BOOT_DIR:=$PSL_WORK/$PSL_FW_VERSION/boot}"          # 解包后的 boot/init_boot/vendor_boot
: "${PSL_IMAGES_DIR:=$PSL_WORK/$PSL_FW_VERSION/images}"
: "${PSL_FS_DIR:=/Volumes/psl-casefs/$PSL_FW_VERSION/fs}"    # vendor_dlkm、system_dlkm 等
: "${PSL_TOOLS:=$PSL_WORK/tools}"                            # AOSP mkbootimg / avbtool

: "${CACHE_DIR:=$STAGEA_DIR/cache}"
: "${OUT_DIR:=$STAGEA_DIR/out}"
: "${LOG_DIR:=$STAGEA_DIR/logs}"
mkdir -p "$CACHE_DIR" "$OUT_DIR" "$LOG_DIR"

# docker：用只含 {} 的 config.json，避免 macOS 钥匙串弹窗
if [ -z "${DOCKER_CONFIG:-}" ]; then
  export DOCKER_CONFIG="$CACHE_DIR/dockercfg"
  mkdir -p "$DOCKER_CONFIG"
  [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
fi
DOCKER=(docker)
: "${DEBIAN_IMAGE:=debian:bookworm}"
: "${DOCKER_PLATFORM:=linux/arm64}"

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
die() { log "错误: $*"; exit 1; }

sha256_of() { if command -v sha256sum >/dev/null; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi; }
