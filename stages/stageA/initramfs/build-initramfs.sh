#!/usr/bin/env bash
# A2：构建 PSL initramfs。
# 产物:
#   out/initramfs/psl-initramfs.cpio.lz4   纯 PSL（busybox + psl-tool + /init），不含任何原厂文件
#   out/local-only/init_boot.psl.img       原厂 init_boot ramdisk + PSL（/init → /init.android），仅本地验证打包
# 用法: initramfs/build-initramfs.sh [--no-stock]
source "$(dirname "$0")/../env.sh"
EXTRA=()
if [ "${1:-}" != "--no-stock" ] && [ -f "$PSL_BOOT_DIR/init_boot/ramdisk" ]; then
  EXTRA=(-v "$PSL_BOOT_DIR/init_boot:/stock:ro")
fi
"${DOCKER[@]}" run --rm --platform "$DOCKER_PLATFORM" -v "$STAGEA_DIR/initramfs:/src:ro" -v "$PSL_TOOLS:/tools:ro" \
  -v "$OUT_DIR:/out" ${EXTRA[@]+"${EXTRA[@]}"} "$DEBIAN_IMAGE" /src/in-container/build.sh
cat "$OUT_DIR/initramfs/SHA256SUMS"; [ -f "$OUT_DIR/local-only/SHA256SUMS" ] && cat "$OUT_DIR/local-only/SHA256SUMS"
