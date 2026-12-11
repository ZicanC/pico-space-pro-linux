#!/usr/bin/env bash
# 用阶段 A 的 initramfs 和 rootfs 在 QEMU 里把自编内核启动到 systemd，经串口登录后检查 A1 新开的功能。
# 两种根各跑一次：ext4（可写的开发根）和 erofs 槽镜像（只读根 + dm-verity）。阶段 A 的产物只读引用。
# 用法: test/boot-stagea.sh [变体=psl]        日志: logs/boot-stagea-<变体>-{ext4,erofs}.log、…-summary.txt
source "$(dirname "$0")/../env.sh"
V=${1:-psl}
[ -f "$OUT_DIR/$V/Image" ] || die "先构建 $V"
for f in initramfs/psl-initramfs.cpio.lz4 rootfs/psl-rootfs-aarch64.ext4 rootfs/psl-rootfs-aarch64.erofs; do [ -f "$STAGEA_OUT/$f" ] || die "缺少阶段 A 的产物 $f"; done
docker run --rm --platform "$DOCKER_PLATFORM" -v "$KERNEL_DIR:/k:ro" -v "$OUT_DIR/$V:/kern:ro" -v "$LOG_DIR:/logs" \
  -v "$STAGEA_OUT/initramfs:/i:ro" -v "$STAGEA_OUT/rootfs:/r:ro" "$BUILD_IMAGE" /k/test/in-container/boot-stagea.sh "$V"
