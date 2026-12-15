#!/usr/bin/env bash
# 重新解析图形会话的包闭包并下载（要联网）。只在改了 packages.*.txt 或 stageA 换了锁定数据库 / 包集合时才需要。
# 环境（同 build-rootfs.sh）：Builder VM 的 SDK 根上的一次性 chroot（root，--privileged 挂 loop，联网）；
# PSL_BUILD_BACKEND=docker 时是 stageA 的 psl-alarm-host 特权容器。两条路径跑同一个 in-container/lock.sh、同样的挂载点。
# build-rootfs.sh 在 stageA 的锁定数据库或包集合变了时自动调用这里。
source "$(dirname "$0")/../env.sh"
mkdir -p "$CACHE_DIR/pkg" "$OUT_DIR/lock"
rm -f "$OUT_DIR/lock/packages.lock"
vols=(-v "$COMP_DIR/rootfs:/src:ro" -v "$STAGEA_DIR/out/rootfs:/base:ro" -v "$STAGEA_DIR/cache/rootfs-lock-db:/lockdb:ro"
      -v "$STAGEA_DIR/cache/pkg:/cache-stagea:ro" -v "$PSL_WORK/devtools/cache/pkg:/cache-devtools:ro")
if [ "$PSL_BUILD_BACKEND" = docker ]; then
  HOST_IMG=$(docker images psl-alarm-host --format '{{.Repository}}:{{.Tag}}' | head -1)
  [ -n "$HOST_IMG" ] || die "没有 psl-alarm-host 镜像：先构建 stageA（rootfs/build-rootfs.sh）"
  docker run --rm --privileged --platform "$DOCKER_PLATFORM" "${vols[@]}" \
    -v "$CACHE_DIR:/cache" -v "$OUT_DIR/lock:/out" "$HOST_IMG" bash /src/in-container/lock.sh
else
  # /cache 像 docker 的可写绑定挂载（bind：新下载的包写回 cache/）；/out 开始为空、结束后并回 out/lock
  log "Builder VM：SDK 根上的一次性 chroot（psl builder sdk-run --root --privileged --net）"
  builder_run --root --privileged --net --no-caches --name compositor-relock "${vols[@]}" \
    -v "$CACHE_DIR:/cache:bind" -v "$OUT_DIR/lock:/out:out" -- bash /src/in-container/lock.sh
fi
[ -s "$OUT_DIR/lock/packages.lock" ] || die "没有生成 packages.lock"
mv "$OUT_DIR/lock/packages.lock" "$COMP_DIR/rootfs/packages.lock"
log "已更新 rootfs/packages.lock"
