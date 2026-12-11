#!/usr/bin/env bash
# A3 验证：在 arm64 容器里对 rootfs 镜像做 chroot 检查、pacman 联网检查和 systemd-nspawn 启动。
source "$(dirname "$0")/../env.sh"
HOST_IMG=$("$STAGEA_DIR/rootfs/fetch-bootstrap.sh" 2>/dev/null | tail -1)
"${DOCKER[@]}" run --rm --privileged --platform "$DOCKER_PLATFORM" \
  -v "$STAGEA_DIR/rootfs:/src:ro" -v "$OUT_DIR/rootfs:/out" "$HOST_IMG" /src/in-container/verify.sh
