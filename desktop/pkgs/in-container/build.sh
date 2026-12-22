#!/bin/bash
# psl-sdk 容器里（以 root 启动）：以 psl 用户对每个包目录跑 makepkg。构建依赖（wayland-protocols、vulkan-headers、
# openxr，psl-shell 用的 cairo、pango、librsvg 等）都已经在 SDK 镜像里，这里只核对。
#   /work/desktop（只读）  /work/monado-pico/sim、/work/simulator/backend（只读，psl-desktop-tests 用）  /out（包输出）
# 参数：要构建的包目录名…
set -euo pipefail
log() { printf '[pkgs %s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
for n in wayland-protocols vulkan-headers openxr wayland cairo pango librsvg json-c libxkbcommon systemd-libs glib2; do
  pacman --dbpath /usr/lib/psl/pacman -Q "$n" >/dev/null 2>&1 || { log "SDK 镜像里没有构建依赖 $n"; exit 1; }
done
B=/b; rm -rf $B; mkdir -p $B/d $B/build $B/srcdest $B/pkgdest
cp -a /work/desktop/pkgs /work/desktop/src $B/d/
chown -R psl:psl $B
for name in "$@"; do
  log "makepkg：$name"
  ( cd $B/d/pkgs/$name && setpriv --reuid=psl --regid=psl --init-groups env HOME=/home/psl \
      PSL_JOBS="${JOBS:-3}" MAKEFLAGS="-j${JOBS:-3}" PSL_WORK_SRC=/work \
      BUILDDIR=$B/build SRCDEST=$B/srcdest PKGDEST=$B/pkgdest PKGEXT=.pkg.tar.zst \
      PACKAGER='PSL desktop build <psl@localhost>' SOURCE_DATE_EPOCH=1796926872 \
      makepkg --nodeps --force --noconfirm --skippgpcheck )
done
cp $B/pkgdest/*.pkg.tar.zst /out/
ls -l /out/*.pkg.tar.zst >&2
