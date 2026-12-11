#!/usr/bin/env bash
# 在 arm64 Debian 容器里用 QEMU virt + 测试内核跑 initramfs 场景测试。用法: [KDIR=内核目录] run-tests.sh [测试名]
source "$(dirname "$0")/../../env.sh"
mkdir -p "$LOG_DIR/qemu"
"${DOCKER[@]}" run --rm --platform "$DOCKER_PLATFORM" -v "$STAGEA_DIR/initramfs/test:/src:ro" \
  -v "$OUT_DIR/qemu-assets:/a:ro" -v "${KDIR:-$OUT_DIR/test-kernel}:/k:ro" -v "$OUT_DIR/initramfs:/i:ro" -v "$LOG_DIR/qemu:/logs" \
  "$DEBIAN_IMAGE" /src/in-container/qemu-tests.sh "${1:-}"
