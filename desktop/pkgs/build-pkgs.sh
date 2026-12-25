#!/usr/bin/env bash
# 在 Builder VM 的 SDK 根（一次性 chroot）里构建本目录的包 → out/repo/；PSL_BUILD_BACKEND=docker 时在 psl-sdk 容器里。
# 两条路径跑的是同一个 in-container/build.sh、同样的挂载点。输入（配方、源码）没变就跳过；--force 重建。
#   psl-desktop（psl-spaced、psl-spacectl、psl-shell、psl-pinyin、浏览器的启动脚本和它的字、会话脚本、单元、默认配置）
#   psl-desktop-tests（验证用：能回放录制的 copro-sim）
# PKGS="名字…" 只构建其中几个。
source "$(dirname "$0")/../env.sh"
FORCE=0; [ "${1:-}" = --force ] && FORCE=1
if [ "$PSL_BUILD_BACKEND" = docker ]; then
  docker image inspect psl-sdk:latest >/dev/null 2>&1 || die "没有 psl-sdk:latest：先在 devtools 里 bin/psl sdk build --backend docker"
fi
REPO="$OUT_DIR/repo"; mkdir -p "$REPO"
hash_tree() {  # 一组目录/文件的内容哈希（不含点文件、构建目录）
  (cd "$PSL_WORK" && find "$@" \( -name '.*' -o -name 'build*' -o -name out -o -name '*.o' \) -prune -o -type f -print0 \
     | LC_ALL=C sort -z | xargs -0 shasum -a 256 | shasum -a 256 | cut -d' ' -f1)
}
build_packages() {  # 构建时另外装的包（rootfs/packages.build.txt）在锁文件里的那几行
  sed 's/#.*//' "$DESK_DIR/rootfs/packages.build.txt" | xargs -n 1 | while read -r n; do awk -v n="$n" '!/^#/ && $3 == n' "$DESK_DIR/rootfs/packages.lock"; done
}
inputs() {  # 名字以 build 开头的文件 hash_tree 会跳过，单独加进来
  { case "$1" in
      psl-desktop) hash_tree desktop/pkgs/psl-desktop desktop/src/psl-spaced desktop/src/psl-spacectl desktop/src/psl-shell desktop/src/psl-pinyin desktop/src/psl-browser desktop/src/shell-proto desktop/src/protocols
                   build_packages; cat "$DESK_DIR/src/build-dev.sh" ;;
      psl-desktop-tests) hash_tree desktop/pkgs/psl-desktop-tests monado-pico/sim simulator/backend ;;
    esac; cat "$DESK_DIR/pkgs/in-container/build.sh"; } | shasum -a 256 | cut -d' ' -f1
}
PKGLIST="psl-desktop psl-desktop-tests"
todo=()
for p in ${PKGS:-$PKGLIST}; do
  h=$(inputs "$p")
  if [ "$FORCE" = 0 ] && [ "$(cat "$REPO/$p.inputs" 2>/dev/null)" = "$h" ] && [ -f "$REPO/$(cat "$REPO/$p.current" 2>/dev/null)" ]; then
    log "${p}：输入没变，跳过"
  else
    todo+=("$p"); echo "$h" > "$REPO/$p.inputs.new"
  fi
done
if [ ${#todo[@]} -gt 0 ]; then
  wait_load
  mkdir -p "$CACHE_DIR/pkg" "$OUT_DIR/repo-new"; rm -f "$OUT_DIR/repo-new"/*
  # monado-pico/sim 和 simulator/backend：回放版 copro-sim 的源码；/pkg、/pkg-ro/*：包缓存，构建依赖从这里装。都是只读
  vols=(-v "$DESK_DIR:/work/desktop:ro" -v "$PSL_WORK/monado-pico/sim:/work/monado-pico/sim:ro" -v "$PSL_WORK/simulator/backend:/work/simulator/backend:ro"
        -v "$CACHE_DIR/pkg:/pkg:ro" -v "$STAGEA_DIR/cache/pkg:/pkg-ro/stagea:ro" -v "$COMP_DIR/cache/pkg:/pkg-ro/compositor:ro" -v "$PSL_WORK/devtools/cache/pkg:/pkg-ro/devtools:ro")
  if [ "$PSL_BUILD_BACKEND" = docker ]; then
    docker run --rm --name "$NAME_PREFIX-pkgbuild" --platform "$DOCKER_PLATFORM" -u root -e JOBS="$JOBS" "${vols[@]}" \
      -v "$OUT_DIR/repo-new:/out" \
      psl-sdk:latest bash /work/desktop/pkgs/in-container/build.sh "${todo[@]}" 2>&1 | tee "$LOG_DIR/pkg-build.full.log"
  else
    log "Builder VM：SDK 根上的一次性 chroot（psl builder sdk-run）"
    builder_run --root --no-caches --name desktop-pkgs -e JOBS="$JOBS" "${vols[@]}" -v "$OUT_DIR/repo-new:/out:out" \
      -- bash /work/desktop/pkgs/in-container/build.sh "${todo[@]}" 2>&1 | tee "$LOG_DIR/pkg-build.full.log"
  fi
  for p in "${todo[@]}"; do
    new=$(cd "$OUT_DIR/repo-new" && ls "$p"-[0-9]*.pkg.tar.zst)
    rm -f "$REPO/$p"-[0-9]*.pkg.tar.zst
    mv "$OUT_DIR/repo-new/$new" "$REPO/"; echo "$new" > "$REPO/$p.current"; mv "$REPO/$p.inputs.new" "$REPO/$p.inputs"
  done
  rmdir "$OUT_DIR/repo-new" 2>/dev/null || true
fi
cur=(); for p in $PKGLIST; do [ -f "$REPO/$p.current" ] && cur+=("$(cat "$REPO/$p.current")"); done
(cd "$REPO" && shasum -a 256 "${cur[@]}" > SHA256SUMS && cat SHA256SUMS)
