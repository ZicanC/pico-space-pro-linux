#!/usr/bin/env bash
# A3 验证：在 arm64 容器里对 rootfs 镜像做 chroot 检查、pacman 联网检查和 systemd-nspawn 启动。
# 后端（env.sh）：默认 Builder VM（builder/job.sh alarm：引导 tarball 解开的目录代替 psl-alarm-host 容器，
# 产物目录复制到虚拟机的缓存盘上挂进去），PSL_BUILD_BACKEND=docker 用容器；verify.sh 相同。
source "$(dirname "$0")/../env.sh"
if [ "$PSL_BUILD_BACKEND" = builder ]; then
  # /out：out/rootfs 复制到虚拟机缓存盘上可写地挂进去（loop 设备不能用 9p 上的文件）；verify.sh 写的 nspawn-boot.log 取回 out/rootfs
  vjob --name stagea-verify-rootfs --collect "$(wrel "$OUT_DIR/rootfs")" alarm -v "$(wrel "$STAGEA_DIR/rootfs"):/src:ro" \
    --copy "$(wrel "$OUT_DIR/rootfs"):/out" -e PSL_NSPAWN_NET=--private-network -- /src/in-container/verify.sh
  exit $?
fi
HOST_IMG=$("$STAGEA_DIR/rootfs/fetch-bootstrap.sh" 2>/dev/null | tail -1)
"${DOCKER[@]}" run --rm --privileged --platform "$DOCKER_PLATFORM" \
  -v "$STAGEA_DIR/rootfs:/src:ro" -v "$OUT_DIR/rootfs:/out" "$HOST_IMG" /src/in-container/verify.sh
