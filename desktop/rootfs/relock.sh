#!/usr/bin/env bash
# 重新解析三个应用的包闭包并下载（要联网）。只在改了 packages.*.txt、stageA 换了锁定数据库，
# 或者 compositor 的测试 rootfs 换了包集合时才需要。结果写回源码目录的 rootfs/packages.lock（要拷回主仓库）。
# 环境同 build-rootfs.sh：Builder VM 的 SDK 根上的一次性 chroot（root，--privileged，联网）；PSL_BUILD_BACKEND=docker 时
# 是 stageA 的 psl-alarm-host 特权容器。两条路径跑同一个 in-container/lock.sh、同样的挂载点。
source "$(dirname "$0")/../env.sh"
base_rootfs >/dev/null
mkdir -p "$CACHE_DIR/pkg" "$OUT_DIR/lock"
rm -f "$OUT_DIR/lock/packages.lock"
vols=(-v "$DESK_DIR/rootfs:/src:ro" -v "$COMP_DIR/out/rootfs:/base:ro" -v "$STAGEA_DIR/cache/rootfs-lock-db:/lockdb:ro"
      -v "$STAGEA_DIR/cache/pkg:/cache-ro/stagea:ro" -v "$COMP_DIR/cache/pkg:/cache-ro/compositor:ro"
      -v "$PSL_WORK/devtools/cache/pkg:/cache-ro/devtools:ro")
if [ "$PSL_BUILD_BACKEND" = docker ]; then
  HOST_IMG=$(host_image)
  docker run --rm --name "$NAME_PREFIX-relock" --privileged --platform "$DOCKER_PLATFORM" "${vols[@]}" \
    -v "$CACHE_DIR:/cache" -v "$OUT_DIR/lock:/out" "$HOST_IMG" bash /src/in-container/lock.sh
else
  log "Builder VM：SDK 根上的一次性 chroot（psl builder sdk-run --root --privileged --net）"
  builder_run --root --privileged --net --no-caches --name desktop-relock "${vols[@]}" \
    -v "$CACHE_DIR:/cache:bind" -v "$OUT_DIR/lock:/out:out" -- bash /src/in-container/lock.sh
fi
[ -s "$OUT_DIR/lock/packages.lock" ] || die "没有生成 packages.lock"
log "新的锁文件在 $OUT_DIR/lock/packages.lock：核对后拷回主仓库的 desktop/rootfs/packages.lock，再 tools/workspace.py prepare"
