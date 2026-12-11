#!/usr/bin/env bash
# 仅本地（含原厂文件）：真实原厂 vendor ramdisk + 合并的 init_boot ramdisk，验证交给原厂 init。日志写 logs/local-only/。
source "$(dirname "$0")/../../env.sh"
mkdir -p "$LOG_DIR/local-only"
[ -f "$OUT_DIR/local-only/init_boot-ramdisk.psl+stock.cpio.lz4" ] || die "先运行 initramfs/build-initramfs.sh"
"${DOCKER[@]}" run --rm --platform "$DOCKER_PLATFORM" -v "$STAGEA_DIR/initramfs/test:/src:ro" \
  -v "$PSL_BOOT_DIR/vendor_boot:/stock:ro" -v "$OUT_DIR/local-only:/lo:ro" -v "$OUT_DIR/test-kernel:/k:ro" -v "$LOG_DIR/local-only:/logs" \
  "$DEBIAN_IMAGE" /src/in-container/local-stock-handoff.sh
