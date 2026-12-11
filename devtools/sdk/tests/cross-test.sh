#!/bin/bash
# SDK 自测：交叉模式（PSL_SYSROOT）的工具链文件、env.sh、meson 交叉文件。
# 在一次性 SDK 容器里以 root 运行（clang/lld 只装进这个用完即删的容器，不进 SDK 镜像）：
#   psl sdk run --root -w devtools/sdk/tests -- bash cross-test.sh
# sysroot：从 SDK 自身复制出一个最小 sysroot（头文件、GCC 运行时、链接 hello 需要的库、openxr 的 .pc 和 CMake 配置）。
# 刻意复制而不是软链接：CMake 生成的 *Targets.cmake 发现 realpath 与原安装目录相同就会退回 /usr，软链接会掩盖问题。
# 判据：编译/链接命令里的头文件和库路径全部在 sysroot 里；产物是 aarch64 ELF 且能运行。
# 容器外（macOS + brew llvm/lld）没有测过。
set -euo pipefail
log() { printf '[cross-test %s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
HERE=$(cd "$(dirname "$0")" && pwd)

log "从锁定数据库安装 clang + lld（只在这个临时容器里）"
pacman -S --noconfirm --needed clang lld >/tmp/pacman.log 2>&1 || { tail -30 /tmp/pacman.log; exit 1; }
clang --version | head -1; ld.lld --version

SR=/tmp/psl-sysroot
log "组最小 sysroot：$SR"
rm -rf $SR && mkdir -p $SR/usr/lib/pkgconfig $SR/usr/lib/cmake
cp -a /usr/include $SR/usr/
cp -a /usr/lib/gcc $SR/usr/lib/
for f in crt1.o Scrt1.o crti.o crtn.o libc.so libc.so.6 libc_nonshared.a ld-linux-aarch64.so.1 \
         libm.so libm.so.6 libmvec.so libmvec.so.1 libgcc_s.so libgcc_s.so.1 libstdc++.so libstdc++.so.6* \
         libjsoncpp.so* libopenxr_loader.so*; do
  for g in /usr/lib/$f; do [ -e "$g" ] && cp -a "$g" $SR/usr/lib/; done
done
cp -a /usr/lib/pkgconfig/openxr.pc $SR/usr/lib/pkgconfig/
cp -a /usr/lib/cmake/openxr $SR/usr/lib/cmake/
ln -s usr/lib $SR/lib
echo "  $(du -sh $SR | cut -f1)，$(find $SR -type f | wc -l) 个文件"
export PSL_SYSROOT=$SR

log "1) CMake：PSL_SYSROOT=$SR + toolchain.cmake（交叉模式）"
rm -rf /tmp/hello && cp -r "$HERE/hello-openxr" /tmp/hello && cd /tmp/hello
cmake -S . -B build -G Ninja -DCMAKE_TOOLCHAIN_FILE=/opt/psl-sdk/toolchain.cmake -DCMAKE_EXPORT_COMPILE_COMMANDS=ON \
  > /tmp/cmake.log 2>&1 || { cat /tmp/cmake.log; exit 1; }
grep -E 'PSL:|compiler identification' /tmp/cmake.log
cmake --build build -v > /tmp/build.log 2>&1 || { cat /tmp/build.log; exit 1; }
grep -E '^\[[0-9]/[0-9]\]' /tmp/build.log | sed 's/^/  /' | cut -c1-400
file build/hello-openxr
readelf -h build/hello-openxr | grep -E 'Class|Machine'
readelf -p .comment build/hello-openxr | grep -E 'clang|Linker' || true
./build/hello-openxr
grep -q -- "--target=aarch64-unknown-linux-gnu" build/compile_commands.json || { log "编译命令里没有 --target"; exit 1; }
grep -q -- "--sysroot=$SR" build/compile_commands.json || { log "编译命令里没有 --sysroot"; exit 1; }
LINK=$(grep -E '^\[2/2\]' /tmp/build.log)
case "$LINK" in *"$SR/usr/lib/libopenxr_loader.so"*) log "  链接用的是 sysroot 里的 libopenxr_loader：OK";;
  *) log "  链接没有用 sysroot 里的 libopenxr_loader：$LINK"; exit 1;; esac
if grep -oE -- '(-I|-isystem )[^ "]+' build/compile_commands.json | grep -v "$SR"; then log "  有 sysroot 外的头文件路径"; exit 1; fi
log "  头文件/库路径全部在 sysroot 里"

log "2) env.sh（交叉模式）：CC/CXX/pkg-config"
# shellcheck disable=SC1091
. /opt/psl-sdk/env.sh
echo "PSL_SDK_MODE=$PSL_SDK_MODE"
echo "CC=$CC"
echo "LDFLAGS=$LDFLAGS"
echo "CMAKE_TOOLCHAIN_FILE=$CMAKE_TOOLCHAIN_FILE"
echo "PKG_CONFIG_SYSROOT_DIR=$PKG_CONFIG_SYSROOT_DIR PKG_CONFIG_LIBDIR=$PKG_CONFIG_LIBDIR"
PC=$(pkg-config --cflags --libs openxr)
echo "pkg-config --cflags --libs openxr: $PC"
case "$PC" in *"-I$SR/usr/include"*"-L$SR/usr/lib"*) ;; *) log "  pkg-config 没有加 sysroot 前缀"; exit 1;; esac
# shellcheck disable=SC2086
$CC $LDFLAGS -o /tmp/hello-env /tmp/hello/hello.c $PC
file /tmp/hello-env
/tmp/hello-env

log "3) Meson 交叉文件：$PSL_MESON_CROSS_ARGS"
rm -rf /tmp/mt && mkdir -p /tmp/mt && cd /tmp/mt && cp /tmp/hello/hello.c .
printf "project('psl_cross', 'c')\nexecutable('hello-meson', 'hello.c', dependencies: dependency('openxr'))\n" > meson.build
# shellcheck disable=SC2086
meson setup build $PSL_MESON_CROSS_ARGS > /tmp/meson.log 2>&1 || { cat /tmp/meson.log; exit 1; }
grep -E 'Host machine|C compiler for the host|C linker for the host|Run-time dependency' /tmp/meson.log
meson compile -C build > /tmp/meson-build.log 2>&1 || { cat /tmp/meson-build.log; exit 1; }
grep -q -- "-L$SR/usr/lib\|$SR/usr/lib/libopenxr_loader" build/build.ninja && log "  meson 链接参数在 sysroot 里：OK" \
  || { log "  meson 链接参数不在 sysroot 里"; grep -n openxr build/build.ninja; exit 1; }
file build/hello-meson
build/hello-meson
log "交叉模式自测通过（容器内，clang $(clang -dumpversion)，最小 sysroot 复制自 SDK）"
