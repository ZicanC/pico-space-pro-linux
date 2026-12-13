#!/usr/bin/env bash
# 在 stageA rootfs 的副本上装图形会话 → out/rootfs/psl-compositor-rootfs-aarch64.ext4（QEMU 验证用）。
# 不改 stageA 的任何文件。输入（基础镜像、锁文件、本地包）没变时跳过；--force 重建。
# 注意：这个镜像不是逐位可复现的（在挂载的 ext4 上安装）；装了什么是确定的（packages.manifest 与预期集合逐项相同）。
source "$(dirname "$0")/../env.sh"
FORCE=0; [ "${1:-}" = --force ] && FORCE=1
# 构建环境：Builder VM 的 SDK 根上的一次性 chroot（root；loop 设备经 /dev 可用，和特权容器一样）；
# PSL_BUILD_BACKEND=docker 时是 stageA 的 psl-alarm-host 特权容器。两条路径跑同一个 in-container/mkrootfs.sh、同样的挂载点。
if [ "$PSL_BUILD_BACKEND" = docker ]; then
  HOST_IMG=$(docker images psl-alarm-host --format '{{.Repository}}:{{.Tag}}' | head -1)
  [ -n "$HOST_IMG" ] || die "没有 psl-alarm-host 镜像：先构建 stageA"
fi
SIM_REPO="$PSL_WORK/devtools/out/repo/psl"
ls "$SIM_REPO"/psl-copro-sim-[0-9]*.pkg.tar.zst >/dev/null 2>&1 || die "没有 psl-copro-sim 包：先在 devtools 里 bin/psl repo build（或 psl pkg build --all）"
OUT="$OUT_DIR/rootfs"; mkdir -p "$OUT"
# 与 stageA 对齐：锁文件记着它是对哪一份 stageA（锁定数据库 + 已装的包集合）解析的。stageA 变了就先重新解析
# （stageA 已经带上的包会从本目录的锁里消失；只有锁里还有包而缓存里没有时才需要联网）。
lock_matches_stagea() {
  local r
  for r in core extra alarm; do
    [ "$(awk -v r=$r '$1=="#db" && $2==r {print $3}' "$COMP_DIR/rootfs/packages.lock")" = "$(shasum -a 256 "$STAGEA_DIR/cache/rootfs-lock-db/$r.db" | cut -d' ' -f1)" ] || return 1
  done
  [ "$(awk '$1=="#base-packages"{print $2}' "$COMP_DIR/rootfs/packages.lock")" = \
    "$(grep -v '^#' "$STAGEA_DIR/out/rootfs/packages.manifest" | awk 'NF {print $1" "$2}' | LC_ALL=C sort | shasum -a 256 | cut -d' ' -f1)" ]
}
if ! lock_matches_stagea; then
  log "stageA 的锁定数据库或包集合变了：重新解析 rootfs/packages.lock"
  "$COMP_DIR/rootfs/relock.sh"
  lock_matches_stagea || die "relock 之后锁文件仍与 stageA 不符（stageA 正在重建？稍后重试）"
fi
stamp=$( { grep ' psl-rootfs-aarch64.ext4$' "$STAGEA_DIR/out/rootfs/SHA256SUMS"; shasum -a 256 "$COMP_DIR/rootfs/packages.lock" \
           "$COMP_DIR/rootfs/in-container/mkrootfs.sh" "$OUT_DIR/repo/SHA256SUMS" "$SIM_REPO"/psl-copro-sim-[0-9]*.pkg.tar.zst; } | shasum -a 256 | cut -d' ' -f1)
if [ "$FORCE" = 0 ] && [ "$(cat "$OUT/inputs" 2>/dev/null)" = "$stamp" ] && [ -f "$OUT/psl-compositor-rootfs-aarch64.ext4" ]; then
  log "rootfs：输入没变，跳过"; cat "$OUT/build-info.txt"; exit 0
fi
wait_load
vols=(-v "$COMP_DIR/rootfs:/src:ro" -v "$STAGEA_DIR/out/rootfs:/base:ro" -v "$STAGEA_DIR/cache/rootfs-lock-db:/lockdb:ro"
      -v "$OUT_DIR/repo:/repo:ro" -v "$SIM_REPO:/copro-sim:ro"
      -v "$CACHE_DIR:/cache:ro" -v "$STAGEA_DIR/cache/pkg:/cache-stagea:ro" -v "$PSL_WORK/devtools/cache/pkg:/cache-devtools:ro")
if [ "$PSL_BUILD_BACKEND" = docker ]; then
  docker run --rm --privileged --platform "$DOCKER_PLATFORM" "${vols[@]}" \
    -v "$OUT:/out" "$HOST_IMG" bash /src/in-container/mkrootfs.sh 2>&1 | tee "$LOG_DIR/rootfs-build.full.log"
else
  # /out 是“只写”挂载：开始为空，结束后结果并回 out/rootfs（同名文件逐个原子替换；镜像在同一个卷上直接改名）
  log "Builder VM：SDK 根上的一次性 chroot（psl builder sdk-run --root --privileged）"
  builder_run --root --privileged --no-caches --name compositor-rootfs "${vols[@]}" -v "$OUT:/out:out" \
    -- bash /src/in-container/mkrootfs.sh 2>&1 | tee "$LOG_DIR/rootfs-build.full.log"
fi
echo "$stamp" > "$OUT/inputs"
