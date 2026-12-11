# shellcheck shell=bash
# work/kernel 构建脚本的公共环境。
set -euo pipefail
KERNEL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
: "${PSL_WORK:=$(cd "$KERNEL_DIR/.." && pwd -P)}"
: "${PSL_FW_VERSION:=6.3.1-b19307}"
: "${PSL_BOOT_DIR:=$PSL_WORK/$PSL_FW_VERSION/boot}"           # 原厂 boot/vendor_boot 解包目录（只在测试时按路径引用）
: "${PSL_FS_DIR:=/Volumes/psl-casefs/$PSL_FW_VERSION/fs}"     # 原厂 vendor_dlkm、system_dlkm
: "${STAGEA_OUT:=$PSL_WORK/stageA/out}"                       # 阶段 A 的 initramfs、rootfs（只读引用）
: "${STAGEB_ABI:=$PSL_WORK/stageb-qemu/out/modbuild}"         # Stage B 从原厂 Image/模块恢复的 ABI（只读引用）
CACHE_DIR="$KERNEL_DIR/cache"; OUT_DIR="$KERNEL_DIR/out"; LOG_DIR="$KERNEL_DIR/logs"
mkdir -p "$CACHE_DIR" "$OUT_DIR" "$LOG_DIR"
# docker：用只含 {} 的 config.json，避免 macOS 钥匙串弹窗
if [ -z "${DOCKER_CONFIG:-}" ]; then
  export DOCKER_CONFIG="$CACHE_DIR/dockercfg"; mkdir -p "$DOCKER_CONFIG"
  [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
fi
: "${BUILD_IMAGE:=psl-stageb-base:1}"      # Debian trixie + clang/lld 19.1.7 + qemu（docker/Dockerfile 可重建同样的镜像）
: "${BUILD_VOLUME:=psl-kernel-build}"      # 源码树和构建目录放在 docker 卷里（比文件共享快得多），构建完可删
: "${DOCKER_PLATFORM:=linux/arm64}"
source "$KERNEL_DIR/kernel.conf"
log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
die() { log "错误: $*"; exit 1; }
