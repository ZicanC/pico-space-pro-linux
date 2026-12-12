#!/usr/bin/env bash
# 重新解析图形会话的包闭包并下载（要联网）。只在改了 packages.*.txt 或 stageA 换了锁定数据库 / 包集合时才需要。
source "$(dirname "$0")/../env.sh"
HOST_IMG=$(docker images psl-alarm-host --format '{{.Repository}}:{{.Tag}}' | head -1)
[ -n "$HOST_IMG" ] || die "没有 psl-alarm-host 镜像：先构建 stageA（rootfs/build-rootfs.sh）"
mkdir -p "$CACHE_DIR/pkg" "$OUT_DIR/lock"
docker run --rm --privileged --platform "$DOCKER_PLATFORM" \
  -v "$COMP_DIR/rootfs:/src:ro" -v "$STAGEA_DIR/out/rootfs:/base:ro" -v "$STAGEA_DIR/cache/rootfs-lock-db:/lockdb:ro" \
  -v "$CACHE_DIR:/cache" -v "$STAGEA_DIR/cache/pkg:/cache-stagea:ro" -v "$PSL_WORK/devtools/cache/pkg:/cache-devtools:ro" \
  -v "$OUT_DIR/lock:/out" "$HOST_IMG" bash /src/in-container/lock.sh
mv "$OUT_DIR/lock/packages.lock" "$COMP_DIR/rootfs/packages.lock"
log "已更新 rootfs/packages.lock"
