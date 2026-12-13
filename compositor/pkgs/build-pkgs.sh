#!/usr/bin/env bash
# 在 Builder VM 的 SDK 根（一次性 chroot）里构建本目录的包 → out/repo/；PSL_BUILD_BACKEND=docker 时在 psl-sdk 容器里。
# 两条路径跑的是同一个 in-container/build.sh、同样的挂载点。输入（配方、源码、补丁、Monado 工作树）没变的包跳过；--force 全部重建。
# PKGS="名字…" 只构建其中几个。
#   monado-pico（带 Wayland 窗口 / DRM 租约输出）、psl-compositor（会话配置）、psl-compositor-tests（QEMU 验证用）
source "$(dirname "$0")/../env.sh"
FORCE=0; [ "${1:-}" = --force ] && FORCE=1
if [ "$PSL_BUILD_BACKEND" = docker ]; then
  docker image inspect psl-sdk:latest >/dev/null 2>&1 || die "没有 psl-sdk:latest：先在 devtools 里 bin/psl sdk build --backend docker"
fi
[ -f "$COMP_DIR/rootfs/packages.lock" ] || die "没有 rootfs/packages.lock：先运行 rootfs/relock.sh"
REPO="$OUT_DIR/repo"; mkdir -p "$REPO"
hash_tree() {  # 一组目录/文件的内容哈希（不含点文件、构建目录）
  (cd "$PSL_WORK" && find "$@" \( -name '.*' -o -name 'build*' -o -name out -o -name '*.o' -o -name '*.a' \) -prune -o -type f -print0 \
     | LC_ALL=C sort -z | xargs -0 shasum -a 256 | shasum -a 256 | cut -d' ' -f1)
}
inputs() {
  case "$1" in
    monado-pico) hash_tree compositor/pkgs/monado-pico compositor/pkgs/in-container monado-pico/monado/src monado-pico/monado/CMakeLists.txt monado-pico/monado/cmake pico-copro/src pico-copro/include ;;
    psl-compositor) hash_tree compositor/pkgs/psl-compositor compositor/pkgs/in-container compositor/src/psl-bddisplay compositor/src/psl-vk-instance-ext compositor/docs/05-hmd-output.md ;;
    psl-compositor-tests) hash_tree compositor/pkgs/psl-compositor-tests compositor/pkgs/in-container compositor/src/psl-wl-fill compositor/src/psl-xr-bars ;;
  esac
}
todo=()
for p in ${PKGS:-monado-pico psl-compositor psl-compositor-tests}; do
  h=$(inputs "$p")
  if [ "$FORCE" = 0 ] && [ "$(cat "$REPO/$p.inputs" 2>/dev/null)" = "$h" ] && [ -f "$REPO/$(cat "$REPO/$p.current" 2>/dev/null)" ]; then
    log "${p}：输入没变，跳过"
  else
    todo+=("$p"); echo "$h" > "$REPO/$p.inputs.new"
  fi
done
if [ ${#todo[@]} -gt 0 ]; then
  wait_load
  mkdir -p "$OUT_DIR/repo-new"; rm -f "$OUT_DIR/repo-new"/*
  mkdir -p "$CACHE_DIR/pkg"
  vols=(-v "$COMP_DIR:/work/compositor:ro" -v "$MONADO_PICO_DIR:/work/monado-pico:ro" -v "$PICO_COPRO_DIR:/work/pico-copro:ro"
        -v "$STAGEA_DIR/rootfs/packages.lock:/stagea-lock:ro" -v "$CACHE_DIR/pkg:/cache/pkg:ro" -v "$STAGEA_DIR/cache/pkg:/cache-stagea:ro" -v "$PSL_WORK/devtools/cache/pkg:/cache-devtools:ro")
  if [ "$PSL_BUILD_BACKEND" = docker ]; then
    docker run --rm --platform "$DOCKER_PLATFORM" -u root -e JOBS="$JOBS" "${vols[@]}" \
      -v "$OUT_DIR/repo-new:/out" psl-sdk:latest bash /work/compositor/pkgs/in-container/build.sh "${todo[@]}" 2>&1 | tee "$LOG_DIR/pkg-build.full.log"
  else
    log "Builder VM：SDK 根上的一次性 chroot（psl builder sdk-run）"
    builder_run --root --no-caches --name compositor-pkgs -e JOBS="$JOBS" "${vols[@]}" -v "$OUT_DIR/repo-new:/out:out" \
      -- bash /work/compositor/pkgs/in-container/build.sh "${todo[@]}" 2>&1 | tee "$LOG_DIR/pkg-build.full.log"
  fi
  [ "${PIPESTATUS[0]}" = 0 ] || die "包构建失败（日志 $LOG_DIR/pkg-build.full.log）"
  for p in "${todo[@]}"; do
    new=$(cd "$OUT_DIR/repo-new" && ls "$p"-[0-9]*.pkg.tar.zst)
    # 旧构建删掉，但 stageA 的 local-packages.txt 按文件名 + sha256 钉住的那一份留着（stageA 换到新版本之前它的构建还要用）
    for old in "$REPO/$p"-[0-9]*.pkg.tar.zst; do
      [ -e "$old" ] || continue
      if grep -q "compositor/out/repo/$(basename "$old")\$" "$STAGEA_DIR/rootfs/local-packages.txt" 2>/dev/null \
         && [ "$(basename "$old")" != "$new" ]; then
        log "保留 $(basename "$old")：stageA 的 local-packages.txt 还在引用它"
      else rm -f "$old"; fi
    done
    mv "$OUT_DIR/repo-new/$new" "$REPO/"; echo "$new" > "$REPO/$p.current"; mv "$REPO/$p.inputs.new" "$REPO/$p.inputs"
  done
  rmdir "$OUT_DIR/repo-new" 2>/dev/null || true
fi
# <包名>.current = 当前构建的文件名（目录里可能还留着 stageA 钉住的旧构建）；SHA256SUMS 只列当前构建
cur=()
for p in monado-pico psl-compositor psl-compositor-tests; do
  [ -f "$REPO/$p.current" ] || { f=$(cd "$REPO" && ls "$p"-[0-9]*.pkg.tar.zst 2>/dev/null | tail -n1); [ -n "$f" ] && echo "$f" > "$REPO/$p.current"; }
  [ -f "$REPO/$p.current" ] && cur+=("$(cat "$REPO/$p.current")")
done
(cd "$REPO" && shasum -a 256 "${cur[@]}" > SHA256SUMS && cat SHA256SUMS)
