#!/usr/bin/env bash
# 仅本地（含原厂文件）：真实原厂 vendor ramdisk + 合并的 init_boot ramdisk，验证交给原厂 init。日志写 logs/local-only/。
source "$(dirname "$0")/../../env.sh"
mkdir -p "$LOG_DIR/local-only"
[ -f "$OUT_DIR/local-only/init_boot-ramdisk.psl+stock.cpio.lz4" ] || die "先运行 initramfs/build-initramfs.sh"
if [ "$PSL_BUILD_BACKEND" = builder ]; then   # M5.8：Mac 上的原生 QEMU（PSL_QEMU_ACCEL=hvf 默认，或 tcg）
  PSL_QEMU_NATIVE=1 PSL_QEMU_ACCEL="${PSL_QEMU_ACCEL:-hvf}" QSTOCK="$PSL_BOOT_DIR/vendor_boot" QLO="$OUT_DIR/local-only" \
    QK="$OUT_DIR/test-kernel" QLOGS="$LOG_DIR/local-only" bash "$STAGEA_DIR/initramfs/test/in-container/local-stock-handoff.sh"
  exit $?
fi
"${DOCKER[@]}" run --rm --platform "$DOCKER_PLATFORM" -v "$STAGEA_DIR/initramfs/test:/src:ro" \
  -v "$PSL_BOOT_DIR/vendor_boot:/stock:ro" -v "$OUT_DIR/local-only:/lo:ro" -v "$OUT_DIR/test-kernel:/k:ro" -v "$LOG_DIR/local-only:/logs" \
  "$DEBIAN_IMAGE" /src/in-container/local-stock-handoff.sh
