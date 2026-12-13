#!/usr/bin/env bash
# 在 compositor 的测试 rootfs 的副本上装三个应用和 psl-desktop → out/rootfs/psl-desktop-rootfs-aarch64.ext4（QEMU 验证用）。
# 不改 compositor 和 stageA 的任何文件。输入（基础镜像、锁文件、本目录的包）没变时跳过；--force 重建。
# 这个镜像不是逐位可复现的（在挂载的 ext4 上安装）；装了什么是确定的（packages.manifest 与预期集合逐项相同）。
source "$(dirname "$0")/../env.sh"
FORCE=0; [ "${1:-}" = --force ] && FORCE=1
# 构建环境：Builder VM 的 SDK 根上的一次性 chroot（root；loop 设备经 /dev 可用，和特权容器一样）；
# PSL_BUILD_BACKEND=docker 时是 stageA 的 psl-alarm-host 特权容器。两条路径跑同一个 in-container/mkrootfs.sh、同样的挂载点。
[ "$PSL_BUILD_BACKEND" = docker ] && HOST_IMG=$(host_image)
base_rootfs >/dev/null
[ -f "$OUT_DIR/repo/psl-desktop.current" ] || die "先构建包：pkgs/build-pkgs.sh"
[ -f "$DESK_DIR/rootfs/packages.lock" ] || die "没有 rootfs/packages.lock：先运行 rootfs/relock.sh"
# ROOTFS_OUT 可以换输出目录（M5.8：新后端的镜像先放到别处和旧的比较、确认可用，再替换 out/rootfs）
OUT="${ROOTFS_OUT:-$OUT_DIR/rootfs}"; mkdir -p "$OUT"
# 锁文件是对 stageA 的锁定同步数据库解析的：数据库换了就要重新解析。基础 rootfs 的包集合变了不要求重新解析
# （它由别的会话重建，经常变）；锁定的包和基础镜像里已装的版本冲突时 mkrootfs.sh 会停下
lock_matches_db() {
  local r
  for r in core extra alarm; do
    [ "$(awk -v r=$r '$1=="#db" && $2==r {print $3}' "$DESK_DIR/rootfs/packages.lock")" = "$(shasum -a 256 "$STAGEA_DIR/cache/rootfs-lock-db/$r.db" | cut -d' ' -f1)" ] || return 1
  done
}
lock_matches_db || die "锁文件和 stageA 的锁定数据库不符：运行 rootfs/relock.sh，把新的锁文件拷回主仓库"
stamp=$( { cat "$COMP_DIR/out/rootfs/SHA256SUMS"; shasum -a 256 "$DESK_DIR/rootfs/packages.lock" "$DESK_DIR/rootfs/in-container/mkrootfs.sh" "$OUT_DIR/repo/SHA256SUMS"; } | shasum -a 256 | cut -d' ' -f1)
if [ "$FORCE" = 0 ] && [ "$(cat "$OUT/inputs" 2>/dev/null)" = "$stamp" ] && [ -f "$OUT/psl-desktop-rootfs-aarch64.ext4" ]; then
  log "rootfs：输入没变，跳过"; cat "$OUT/build-info.txt"; exit 0
fi
wait_load
vols=(-v "$DESK_DIR/rootfs:/src:ro" -v "$COMP_DIR/out/rootfs:/base:ro" -v "$STAGEA_DIR/cache/rootfs-lock-db:/lockdb:ro"
      -v "$OUT_DIR/repo:/repo:ro"
      -v "$CACHE_DIR:/cache:ro" -v "$STAGEA_DIR/cache/pkg:/cache-ro/stagea:ro" -v "$COMP_DIR/cache/pkg:/cache-ro/compositor:ro" -v "$PSL_WORK/devtools/cache/pkg:/cache-ro/devtools:ro")
if [ "$PSL_BUILD_BACKEND" = docker ]; then
  docker run --rm --name "$NAME_PREFIX-mkrootfs" --privileged --platform "$DOCKER_PLATFORM" "${vols[@]}" \
    -v "$OUT:/out" "$HOST_IMG" bash /src/in-container/mkrootfs.sh 2>&1 | tee "$LOG_DIR/rootfs-build.full.log"
else
  # /out 是“只写”挂载：开始为空，结束后结果并回 out/rootfs（同名文件逐个原子替换；镜像在同一个卷上直接改名）
  log "Builder VM：SDK 根上的一次性 chroot（psl builder sdk-run --root --privileged）"
  builder_run --root --privileged --no-caches --name desktop-rootfs "${vols[@]}" -v "$OUT:/out:out" \
    -- bash /src/in-container/mkrootfs.sh 2>&1 | tee "$LOG_DIR/rootfs-build.full.log"
fi
echo "$stamp" > "$OUT/inputs"
