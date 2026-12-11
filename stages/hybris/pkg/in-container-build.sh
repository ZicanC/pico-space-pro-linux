#!/usr/bin/env bash
# 在 Arch Linux ARM 构建镜像里运行（root）：用 makepkg 依次构建 android-headers、libhybris。
#   in-container-build.sh <输出目录>
# makepkg 不能以 root 运行：建一个临时用户；构建目录在容器内的 /build（不落到宿主）。
set -euo pipefail
OUT=${1:?}
PKGS=${PKGS:-"android-headers libhybris psl-hybris"}
useradd -m -u 1500 pkgbuild 2>/dev/null || true
mkdir -p /build "$OUT" /hybris/cache/src
chown pkgbuild /build
git config --system --add safe.directory '*'
export SOURCE_DATE_EPOCH
# 只重建一部分包时，先把输出目录里已有的其他包装上（它们是依赖）
for f in "$OUT"/*.pkg.tar.zst; do
  [ -e "$f" ] || continue
  n=$(basename "$f"); skip=0
  for p in $PKGS; do case $n in "$p"-[0-9]*) skip=1 ;; esac; done
  [ $skip = 1 ] || pacman -U --noconfirm "$f" >/dev/null
done
mkdir -p /build/out; cp "$OUT"/*.pkg.tar.zst /build/out/ 2>/dev/null || true
for p in $PKGS; do
  rm -f /build/out/$p-[0-9]*.pkg.tar.zst
  rm -rf "/build/$p"; cp -r "/hybris/pkg/$p" "/build/$p"; chown -R pkgbuild "/build/$p"
  [ "$p" = android-headers ] && cp "/hybris/cache/aosp-$AOSP_TAG.tar" /build/android-headers/
  if [ "$p" = psl-hybris ]; then
    mkdir -p /build/psl-hybris/files
    for d in compat layout container tests tools; do cp -r "/hybris/$d" /build/psl-hybris/files/; done
    chown -R pkgbuild /build/psl-hybris
  fi
  mkdir -p "/build/out"; chown pkgbuild /build/out
  # SRCDEST：git 镜像和下载物放缓存目录，重跑不再联网
  install -d -o pkgbuild /build/srcdest
  [ -d /hybris/cache/src/libhybris ] && cp -r /hybris/cache/src/. /build/srcdest/ && chown -R pkgbuild /build/srcdest
  su pkgbuild -c "cd /build/$p && SRCDEST=/build/srcdest PKGDEST=/build/out PKGEXT=.pkg.tar.zst \
      SOURCE_DATE_EPOCH=$SOURCE_DATE_EPOCH JOBS=$JOBS BUILDDIR=/build/work \
      makepkg --nodeps --noconfirm --skippgpcheck -f ${MAKEPKG_EXTRA:-}" 
  # 把 git 镜像存回缓存
  if [ -d /build/srcdest/libhybris ] && [ ! -d /hybris/cache/src/libhybris ]; then
    cp -r /build/srcdest/libhybris /hybris/cache/src/
  fi
  cp /build/srcdest/extract-headers-*.sh /hybris/cache/src/ 2>/dev/null || true
  pkgfile=$(ls /build/out/$p-*.pkg.tar.zst | head -1)
  pacman -U --noconfirm "$pkgfile" >/dev/null     # 后面的包依赖它
done
cp /build/out/*.pkg.tar.zst "$OUT/"
(cd "$OUT" && sha256sum ./*.pkg.tar.zst | sed 's# \./# #' > SHA256SUMS && cat SHA256SUMS)
