#!/bin/bash
# 调试模式（launch.py start --mode debug）用的桌面：把 psl-desktop 包里的文件按包的样子放进 /out/root。用的是包自己的
# PKGBUILD，但不经过 makepkg、不打包：改一次代码就构建一次，要快。
# 由 launch.py 在 Builder VM 的 SDK 根里运行（psl builder sdk-run），/desktop 是仓库里的 desktop/（只有 src/ 和 pkgs/psl-desktop/），
# /pkg 是桌面镜像的包缓存（desktop/cache/pkg）。
set -euo pipefail
startdir=/desktop/pkgs/psl-desktop
# 固定的目录：同样的源码编出来的程序就一个字节也不差，模拟器只换真的变了的那些
srcdir=/tmp/psl-desktop
pkgdir=/out/root
mkdir -p "$srcdir" "$pkgdir"
# psl-pinyin 要 librime 和 LevelDB 的头文件，SDK 根里没有：从装进镜像的那两个包里取
headers=/tmp/psl-headers
mkdir -p "$headers"
for name in librime leveldb; do
  package=$(find /pkg -name "$name-[0-9]*.pkg.tar.*" ! -name '*.sig' | sort -V | tail -n1)
  [ -n "$package" ] || { echo "包缓存 desktop/cache/pkg 里没有 ${name}：先运行 tools/workspace.py run desktop/rootfs/relock.sh（要联网）" >&2; exit 1; }
  tar -C "$headers" -xf "$package" usr/include
done
export CPATH=$headers/usr/include
# shellcheck source=/dev/null
. "$startdir/PKGBUILD"
build
package
