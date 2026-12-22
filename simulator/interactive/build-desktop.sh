#!/bin/bash
# 调试模式（launch.py start --mode debug）用的桌面：把 psl-desktop 包里的文件按包的样子放进 /out/root。用的是包自己的
# PKGBUILD，但不经过 makepkg、不打包：改一次代码就构建一次，要快。
# 由 launch.py 在 Builder VM 的 SDK 根里运行（psl builder sdk-run），/desktop 是仓库里的 desktop/（只有 src/ 和 pkgs/psl-desktop/）。
set -euo pipefail
startdir=/desktop/pkgs/psl-desktop
# 固定的目录：同样的源码编出来的程序就一个字节也不差，模拟器只换真的变了的那些
srcdir=/tmp/psl-desktop
pkgdir=/out/root
mkdir -p "$srcdir" "$pkgdir"
# shellcheck source=/dev/null
. "$startdir/PKGBUILD"
build
package
