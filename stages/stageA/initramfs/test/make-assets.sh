#!/usr/bin/env bash
# 生成 QEMU 测试素材（需要先构建 rootfs 和测试内核）。素材全部来自开源组件，不含原厂文件。
# 工具（lpmake、mkfs.erofs、sfdisk、bsdtar、lz4）直接用刚构建好的 PSL rootfs：在它的可写副本里 chroot 运行。
# 后端（env.sh）：默认 Builder VM（builder/job.sh alarm：引导 tarball 解开的目录代替 psl-alarm-host 容器，
# 挂载点和下面的脚本完全相同。/h/out 放在虚拟机的缓存盘上（9p 共享上的文件 loop 挂载只能只读、软链接读不了 xattr），
# 跑完逐项拷到作业输出，再取回 out/qemu-assets），PSL_BUILD_BACKEND=docker 用容器。
# 磁盘：素材约十几 GiB（和 Docker 路径一样），虚拟机的缓存盘上还要同样多的临时空间，跑之前宿主至少留 20 GiB
source "$(dirname "$0")/../../env.sh"
mkdir -p "$OUT_DIR/qemu-assets"
INNER='
    cp --sparse=always /h/rootfs/psl-rootfs-aarch64.ext4 /tmp/tools.ext4
    P=/psl; mkdir -p $P; mount -o loop /tmp/tools.ext4 $P
    for d in src kern rootfs out initramfs; do mkdir -p $P/$d; mount --bind /h/$d $P/$d; done
    mount -t proc proc $P/proc; mount -t sysfs sys $P/sys; mount --rbind /dev $P/dev; mount -t tmpfs t $P/tmp
    chroot $P /src/in-container/mkassets.sh
  '
if [ "$PSL_BUILD_BACKEND" = builder ]; then
  vjob --name stagea-assets alarm \
    -v "$(wrel "$STAGEA_DIR/initramfs/test"):/h/src:ro" -v "$(wrel "$OUT_DIR/test-kernel"):/h/kern:ro" \
    -v "$(wrel "$OUT_DIR/rootfs"):/h/rootfs:ro" --out-local /h/out -v "$(wrel "$OUT_DIR/initramfs"):/h/initramfs:ro" \
    -- bash -euc "$INNER"
  vfetch stagea-assets "$OUT_DIR/qemu-assets"      # 整盘镜像是稀疏的：APFS 克隆，不用 --collect
  exit 0
fi
HOST_IMG=$("$STAGEA_DIR/rootfs/fetch-bootstrap.sh" 2>/dev/null | tail -1)
"${DOCKER[@]}" run --rm --privileged --platform "$DOCKER_PLATFORM" -v "$STAGEA_DIR/initramfs/test:/h/src:ro" \
  -v "$OUT_DIR/test-kernel:/h/kern:ro" -v "$OUT_DIR/rootfs:/h/rootfs:ro" -v "$OUT_DIR/qemu-assets:/h/out" -v "$OUT_DIR/initramfs:/h/initramfs:ro" \
  "$HOST_IMG" bash -euc "$INNER"
