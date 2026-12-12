#!/usr/bin/env bash
# 重新解析三个应用的包闭包并下载（要联网）。只在改了 packages.*.txt、stageA 换了锁定数据库，
# 或者 compositor 的测试 rootfs 换了包集合时才需要。结果写回源码目录的 rootfs/packages.lock（要拷回主仓库）。
source "$(dirname "$0")/../env.sh"
HOST_IMG=$(host_image); base_rootfs >/dev/null
mkdir -p "$CACHE_DIR/pkg" "$OUT_DIR/lock"
docker run --rm --name "$NAME_PREFIX-relock" --privileged --platform "$DOCKER_PLATFORM" \
  -v "$DESK_DIR/rootfs:/src:ro" -v "$COMP_DIR/out/rootfs:/base:ro" -v "$STAGEA_DIR/cache/rootfs-lock-db:/lockdb:ro" \
  -v "$CACHE_DIR:/cache" -v "$STAGEA_DIR/cache/pkg:/cache-ro/stagea:ro" -v "$COMP_DIR/cache/pkg:/cache-ro/compositor:ro" \
  -v "$PSL_WORK/devtools/cache/pkg:/cache-ro/devtools:ro" \
  -v "$OUT_DIR/lock:/out" "$HOST_IMG" bash /src/in-container/lock.sh
log "新的锁文件在 $OUT_DIR/lock/packages.lock：核对后拷回主仓库的 desktop/rootfs/packages.lock，再 tools/workspace.py prepare"
