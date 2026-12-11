#!/usr/bin/env bash
# psl-tool 单元测试（需要先构建 rootfs 和 initramfs）：在 PSL rootfs 的可写副本里 chroot 运行，日志写 logs/psl-tool-test.log
source "$(dirname "$0")/../../env.sh"
HOST_IMG=$("$STAGEA_DIR/rootfs/fetch-bootstrap.sh" 2>/dev/null | tail -1)
"${DOCKER[@]}" run --rm --privileged --platform "$DOCKER_PLATFORM" -v "$STAGEA_DIR/initramfs/test:/h/src:ro" \
  -v "$OUT_DIR/initramfs:/h/initramfs:ro" -v "$OUT_DIR/rootfs:/h/rootfs:ro" \
  "$HOST_IMG" bash -euc '
    cp --sparse=always /h/rootfs/psl-rootfs-aarch64.ext4 /tmp/tools.ext4
    P=/psl; mkdir -p $P; mount -o loop /tmp/tools.ext4 $P
    for d in src initramfs; do mkdir -p $P/$d; mount --bind /h/$d $P/$d; done
    mount -t proc proc $P/proc; mount -t sysfs sys $P/sys; mount --rbind /dev $P/dev; mount -t tmpfs t $P/tmp
    chroot $P /src/in-container/psl-tool-test.sh
  ' 2>&1 | tee "$LOG_DIR/psl-tool-test.log"
exit "${PIPESTATUS[0]}"
