#!/usr/bin/env bash
# 用 QEMU virt + 测试内核跑 initramfs 场景测试。用法: [KDIR=内核目录] run-tests.sh [测试名]
# 后端（env.sh 的 PSL_BUILD_BACKEND）：
#   builder（默认，M5.8）：直接在 Mac 上用 Homebrew 的 qemu-system-aarch64 运行 in-container/qemu-tests.sh，不用 Docker；
#            PSL_QEMU_ACCEL=hvf（默认，-cpu host）或 tcg（-cpu max，和容器里一样的确定性模拟）
#   docker：在 arm64 Debian 容器里（Debian 的 QEMU，TCG），和以前一样
source "$(dirname "$0")/../../env.sh"
mkdir -p "$LOG_DIR/qemu"
if [ "$PSL_BUILD_BACKEND" = builder ]; then
  command -v qemu-system-aarch64 >/dev/null || die "没有 qemu-system-aarch64（brew install qemu）"
  PSL_QEMU_NATIVE=1 PSL_QEMU_ACCEL="${PSL_QEMU_ACCEL:-hvf}" QA="$OUT_DIR/qemu-assets" QK="${KDIR:-$OUT_DIR/test-kernel}" \
    QI="$OUT_DIR/initramfs" QLOGS="$LOG_DIR/qemu" bash "$STAGEA_DIR/initramfs/test/in-container/qemu-tests.sh" "${1:-}"
  exit $?
fi
"${DOCKER[@]}" run --rm --platform "$DOCKER_PLATFORM" -v "$STAGEA_DIR/initramfs/test:/src:ro" \
  -v "$OUT_DIR/qemu-assets:/a:ro" -v "${KDIR:-$OUT_DIR/test-kernel}:/k:ro" -v "$OUT_DIR/initramfs:/i:ro" -v "$LOG_DIR/qemu:/logs" \
  "$DEBIAN_IMAGE" /src/in-container/qemu-tests.sh "${1:-}"
