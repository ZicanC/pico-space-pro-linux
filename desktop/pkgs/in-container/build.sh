#!/bin/bash
# psl-sdk 容器里（以 root 启动）：以 psl 用户对每个包目录跑 makepkg。构建依赖（wayland-protocols、vulkan-headers、
# openxr，psl-shell 用的 cairo、pango、librsvg 等）大多已经在 SDK 镜像里，这里只核对；没有的写在 rootfs/packages.build.txt 里，
# 按 packages.lock 从包缓存里装，不联网。
#   /work/desktop（只读）  /work/monado-pico/sim、/work/simulator/backend（只读，psl-desktop-tests 用）
#   /pkg、/pkg-ro/*（包缓存，只读）  /out（包输出）
# 参数：要构建的包目录名…
set -euo pipefail
log() { printf '[pkgs %s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
for n in wayland-protocols vulkan-headers openxr wayland cairo pango librsvg json-c libxkbcommon systemd-libs glib2; do
  pacman --dbpath /usr/lib/psl/pacman -Q "$n" >/dev/null 2>&1 || { log "SDK 镜像里没有构建依赖 $n"; exit 1; }
done
R=/work/desktop/rootfs files=()
for n in $(sed 's/#.*//' $R/packages.build.txt); do
  read -r file sum < <(awk -v n="$n" '!/^#/ && $3 == n { print $5, $6 }' $R/packages.lock) || { log "packages.lock 里没有 $n"; exit 1; }
  p=; for d in /pkg /pkg-ro/*; do [ -f "$d/$file" ] && { p="$d/$file"; break; }; done
  [ -n "$p" ] || { log "缓存里没有 ${file}：先运行 rootfs/relock.sh（要联网）"; exit 1; }
  echo "$sum  $p" | sha256sum -c --quiet - >&2
  files+=("$p")
done
printf '[options]\nArchitecture = aarch64\nSigLevel = Never\n' > /tmp/p.conf
pacman --config /tmp/p.conf --dbpath /usr/lib/psl/pacman --noconfirm -Udd --needed "${files[@]}" >&2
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
