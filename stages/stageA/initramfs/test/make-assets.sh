#!/usr/bin/env bash
# 生成 QEMU 测试素材（需要先构建 rootfs 和测试内核）。素材全部来自开源组件，不含原厂文件。
# 工具（lpmake、mkfs.erofs、sfdisk、bsdtar、lz4）直接用刚构建好的 PSL rootfs：在它的可写副本里 chroot 运行。
source "$(dirname "$0")/../../env.sh"
HOST_IMG=$("$STAGEA_DIR/rootfs/fetch-bootstrap.sh" 2>/dev/null | tail -1)
mkdir -p "$OUT_DIR/qemu-assets"
"${DOCKER[@]}" run --rm --privileged --platform "$DOCKER_PLATFORM" -v "$STAGEA_DIR/initramfs/test:/h/src:ro" \
  -v "$OUT_DIR/test-kernel:/h/kern:ro" -v "$OUT_DIR/rootfs:/h/rootfs:ro" -v "$OUT_DIR/qemu-assets:/h/out" -v "$OUT_DIR/initramfs:/h/initramfs:ro" \
  "$HOST_IMG" bash -euc '
    cp --sparse=always /h/rootfs/psl-rootfs-aarch64.ext4 /tmp/tools.ext4
    P=/psl; mkdir -p $P; mount -o loop /tmp/tools.ext4 $P
    for d in src kern rootfs out initramfs; do mkdir -p $P/$d; mount --bind /h/$d $P/$d; done
    mount -t proc proc $P/proc; mount -t sysfs sys $P/sys; mount --rbind /dev $P/dev; mount -t tmpfs t $P/tmp
    chroot $P /src/in-container/mkassets.sh
  '
