#!/usr/bin/env bash
# 在 psl-sdk 容器里构建本目录的包 → out/repo/。输入（配方、源码）没变就跳过；--force 重建。
#   psl-desktop（psl-spaced、psl-spacectl、会话脚本、单元、默认配置）
source "$(dirname "$0")/../env.sh"
FORCE=0; [ "${1:-}" = --force ] && FORCE=1
docker image inspect psl-sdk:latest >/dev/null 2>&1 || die "没有 psl-sdk:latest：先在 devtools 里 bin/psl sdk build"
REPO="$OUT_DIR/repo"; mkdir -p "$REPO"
hash_tree() {  # 一组目录/文件的内容哈希（不含点文件、构建目录）
  (cd "$PSL_WORK" && find "$@" \( -name '.*' -o -name 'build*' -o -name out -o -name '*.o' \) -prune -o -type f -print0 \
     | LC_ALL=C sort -z | xargs -0 shasum -a 256 | shasum -a 256 | cut -d' ' -f1)
}
p=psl-desktop
h=$( { hash_tree desktop/pkgs/psl-desktop desktop/pkgs/in-container desktop/src/psl-spaced desktop/src/psl-spacectl; shasum -a 256 "$DESK_DIR/src/build-dev.sh"; } | shasum -a 256 | cut -d' ' -f1)
if [ "$FORCE" = 0 ] && [ "$(cat "$REPO/$p.inputs" 2>/dev/null)" = "$h" ] && [ -f "$REPO/$(cat "$REPO/$p.current" 2>/dev/null)" ]; then
  log "${p}：输入没变，跳过"
else
  wait_load
  mkdir -p "$OUT_DIR/repo-new"; rm -f "$OUT_DIR/repo-new"/*
  docker run --rm --name "$NAME_PREFIX-pkgbuild" --platform "$DOCKER_PLATFORM" -u root -e JOBS="$JOBS" \
    -v "$DESK_DIR:/work/desktop:ro" -v "$OUT_DIR/repo-new:/out" \
    psl-sdk:latest bash /work/desktop/pkgs/in-container/build.sh "$p" 2>&1 | tee "$LOG_DIR/pkg-build.full.log"
  new=$(cd "$OUT_DIR/repo-new" && ls "$p"-[0-9]*.pkg.tar.zst)
  rm -f "$REPO/$p"-[0-9]*.pkg.tar.zst
  mv "$OUT_DIR/repo-new/$new" "$REPO/"; echo "$new" > "$REPO/$p.current"; echo "$h" > "$REPO/$p.inputs"
  rmdir "$OUT_DIR/repo-new" 2>/dev/null || true
fi
(cd "$REPO" && shasum -a 256 "$(cat "$p.current")" > SHA256SUMS && cat SHA256SUMS)
