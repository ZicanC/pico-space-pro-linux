#!/usr/bin/env bash
# 构建三个 Arch aarch64 软件包：android-headers、libhybris、psl-hybris → out/pkg/。
#   pkg/build-packages.sh [--check-repro]      （PKGS="psl-hybris" 只重建指定的包）
# --check-repro：再构建一遍到 out/pkg-repro/，比较 SHA-256（两次独立构建应逐位相同）。
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../env.sh
source "$HERE/../env.sh"
REPRO=0; [ "${1:-}" = --check-repro ] && REPRO=1
docker image inspect "$PSL_SDK_IMAGE" >/dev/null 2>&1 || die "没有构建镜像 $PSL_SDK_IMAGE（由 devtools 的 psl sdk build 生成）"

TAR=$CACHE_DIR/aosp-$AOSP_TAG.tar
if [ ! -f "$TAR" ]; then
  log "抓取 AOSP 头文件来源 ($AOSP_TAG)"
  toolsrun -e AOSP_TAG="$AOSP_TAG" -- bash -c 'git config --global --add safe.directory "*"; /hybris/pkg/android-headers/fetch-aosp.sh /hybris/cache /hybris/cache/aosp-'"$AOSP_TAG"'.tar'
fi
want=$(sed -n "s/^sha256sums=('\([0-9a-f]*\)'.*/\1/p" "$HERE/android-headers/PKGBUILD")
got=$(shasum -a 256 "$TAR" | cut -d' ' -f1)
[ "$want" = "$got" ] || die "aosp tar 的 SHA-256 与 PKGBUILD 不一致: $got"

build() { # 输出目录
  mkdir -p "$1"; [ -n "${PKGS:-}" ] || rm -f "$1"/*.pkg.tar.zst
  sdkrun ${PKGS:+-e PKGS="$PKGS"} -- bash /hybris/pkg/in-container-build.sh "/hybris/${1#"$HYBRIS_DIR"/}"
}
log "构建软件包 → out/pkg"
build "$OUT_DIR/pkg" > "$LOG_DIR/build-packages.log" 2>&1 || { tail -30 "$LOG_DIR/build-packages.log" >&2; die "构建失败，见 logs/build-packages.log"; }
cat "$OUT_DIR/pkg/SHA256SUMS"
if [ $REPRO = 1 ]; then
  log "第二次构建（可复现性）→ out/pkg-repro"
  build "$OUT_DIR/pkg-repro" > "$LOG_DIR/build-packages-repro.log" 2>&1 || die "第二次构建失败"
  if diff "$OUT_DIR/pkg/SHA256SUMS" "$OUT_DIR/pkg-repro/SHA256SUMS" > "$LOG_DIR/repro.diff"; then
    echo "REPRO-OK 两次构建的 3 个包逐位相同" | tee -a "$LOG_DIR/build-packages.log"
  else
    echo "REPRO-DIFF 见 logs/repro.diff" | tee -a "$LOG_DIR/build-packages.log"; cat "$LOG_DIR/repro.diff"
  fi
  rm -rf "$OUT_DIR/pkg-repro"
fi
