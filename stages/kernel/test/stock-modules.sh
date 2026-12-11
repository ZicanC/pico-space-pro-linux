#!/usr/bin/env bash
# 仅本地：把全部原厂模块按原厂的三个阶段真的 insmod 一遍，分别在原厂 Image 和自编内核上跑，逐模块比较结果。
# 原厂模块、原厂 Image 只在容器的临时目录里按路径引用，不复制进 work/kernel，日志里只有模块名和加载结果。
# 用法: test/stock-modules.sh [变体=psl]      日志: logs/local-only/stock-modules-{stock,<变体>}.log、…-compare.txt
source "$(dirname "$0")/../env.sh"
V=${1:-psl}
[ -f "$OUT_DIR/$V/Image" ] || die "先构建 $V"
[ -d "$PSL_FS_DIR/vendor_dlkm/lib/modules" ] && [ -f "$PSL_BOOT_DIR/boot/kernel" ] || die "找不到原厂提取物（$PSL_FS_DIR、$PSL_BOOT_DIR）"
mkdir -p "$LOG_DIR/local-only"
docker run --rm --platform "$DOCKER_PLATFORM" -v "$KERNEL_DIR:/k:ro" -v "$OUT_DIR/$V:/kern:ro" -v "$LOG_DIR/local-only:/logs" \
  -v "$PSL_BOOT_DIR:/fw:ro" -v "$PSL_FS_DIR:/fwfs:ro" -v "$PSL_WORK/stageA/initramfs/src:/stagea-src:ro" \
  "$BUILD_IMAGE" /k/test/in-container/stock-modules.sh "$V"
