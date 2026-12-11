#!/usr/bin/env bash
# 对原厂模块目录干跑 initramfs 的模块加载逻辑（只读引用原厂文件，不复制、不加载）。
source "$(dirname "$0")/../../env.sh"
mkdir -p "$LOG_DIR"
"${DOCKER[@]}" run --rm --platform "$DOCKER_PLATFORM" -v "$STAGEA_DIR/initramfs/test:/src:ro" -v "$STAGEA_DIR/initramfs/src/init_functions:/init.src:ro" \
  -v "$PSL_BOOT_DIR/vendor_boot/vendor_ramdisk00.d/lib/modules:/vr:ro" -v "$PSL_FS_DIR:/fs:ro" -v "$LOG_DIR:/logs" \
  "$DEBIAN_IMAGE" sh /src/in-container/stock-dryrun.sh
