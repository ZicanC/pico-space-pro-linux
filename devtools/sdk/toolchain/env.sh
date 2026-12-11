# PSL SDK 环境（SDK 镜像里在 /opt/psl-sdk/env.sh）。POSIX sh，bash/dash/zsh 都能 source。
# SDK 容器里的登录 shell（psl sdk shell、psl sdk run -c、run_in_sdk 的字符串命令 = bash -lc）经
# /etc/profile.d/psl-sdk.sh 自动加载。
#
# 原生模式（默认，SDK 容器里）：只导出下面的 PSL_SDK_* 变量，不改 CC/CXX —— gcc 就是目标系统的编译器，
#   makepkg 和普通构建保持 Arch 的默认行为。CMake 用 -DCMAKE_TOOLCHAIN_FILE=$PSL_SDK_TOOLCHAIN。
# 交叉模式（容器外）：先 export PSL_SYSROOT=<sysroot>（需要 clang + lld），再 source 本文件（宿主上用时把
#   PSL_SDK_DIR 设成放这几个文件的目录）。之后：
#     CC/CXX           clang --target=aarch64-unknown-linux-gnu --sysroot=$PSL_SYSROOT（PSL_CLANG/PSL_CLANGXX 可换）
#     LDFLAGS          前面加 -fuse-ld=lld（PSL_LD 可换）
#     PKG_CONFIG_*     SYSROOT_DIR=$PSL_SYSROOT，LIBDIR=sysroot 里的 pkgconfig 目录，清掉 PKG_CONFIG_PATH
#     CMAKE_TOOLCHAIN_FILE  = $PSL_SDK_TOOLCHAIN（CMake ≥3.21 会读这个环境变量）
#     PSL_MESON_CROSS_ARGS  = --cross-file <生成的 sysroot 常量文件> --cross-file $PSL_SDK_DIR/meson-cross.ini
#   PSL_SYSROOT 和 PSL_SDK_DIR 不能含空白字符：CC/CXX、$PSL_MESON_CROSS_ARGS 和 pkg-config 的输出都会被
#   make/shell/meson 按空格拆开（env.sh 发现时报错并不切换）。macOS 上 sysroot 必须放在区分大小写的卷上
#   （见 toolchain.cmake 顶部）。
#   Meson 常量文件：<私有目录>/psl-sdk-meson-sysroot-<sysroot 路径的 cksum>.ini。私有目录是 $XDG_RUNTIME_DIR，
#   没有时用 ${TMPDIR:-/tmp}/psl-sdk-<uid>（0700，必须属于当前用户且不是软链接，否则报错不生成）。
#   同一个 sysroot 反复 source 复用同一个文件。
#   状态：交叉模式没有在 macOS 宿主上测过（见 toolchain.cmake 顶部）。

PSL_SDK=1
: "${PSL_SDK_DIR:=/opt/psl-sdk}"
PSL_SDK_TOOLCHAIN="$PSL_SDK_DIR/toolchain.cmake"
PSL_SDK_MESON_NATIVE="$PSL_SDK_DIR/meson-native.ini"
PSL_SDK_MESON_CROSS="$PSL_SDK_DIR/meson-cross.ini"
PSL_TRIPLE=aarch64-unknown-linux-gnu
export PSL_SDK PSL_SDK_DIR PSL_SDK_TOOLCHAIN PSL_SDK_MESON_NATIVE PSL_SDK_MESON_CROSS PSL_TRIPLE

if [ -n "${PSL_SYSROOT:-}" ]; then
  case "$PSL_SYSROOT$PSL_SDK_DIR" in
    *[[:space:]]*)
      echo "psl-sdk env.sh: 错误: PSL_SYSROOT（$PSL_SYSROOT）和 PSL_SDK_DIR 不能含空白字符（CC/CXX、PSL_MESON_CROSS_ARGS" \
           "和 pkg-config 的输出都会按空格拆开）：换一个没有空格的目录；没有切换到交叉模式" >&2
      return 1 2>/dev/null || exit 1 ;;
  esac
  PSL_SDK_MODE=cross
  if [ ! -d "$PSL_SYSROOT/usr/include" ]; then
    echo "psl-sdk env.sh: 警告: PSL_SYSROOT=$PSL_SYSROOT 里没有 usr/include，不像 PSL sysroot" >&2
  fi
  CC="${PSL_CLANG:-clang} --target=$PSL_TRIPLE --sysroot=$PSL_SYSROOT"
  CXX="${PSL_CLANGXX:-clang++} --target=$PSL_TRIPLE --sysroot=$PSL_SYSROOT"
  case " ${LDFLAGS:-} " in
    *" -fuse-ld="*) ;;
    *) LDFLAGS="-fuse-ld=${PSL_LD:-lld}${LDFLAGS:+ $LDFLAGS}" ;;
  esac
  PKG_CONFIG_SYSROOT_DIR="$PSL_SYSROOT"
  PKG_CONFIG_LIBDIR="$PSL_SYSROOT/usr/lib/pkgconfig:$PSL_SYSROOT/usr/share/pkgconfig"
  unset PKG_CONFIG_PATH
  CMAKE_TOOLCHAIN_FILE="$PSL_SDK_TOOLCHAIN"
  # Meson 机器文件读不了环境变量：sysroot 写进一个常量文件。放在只属于当前用户的目录里（XDG_RUNTIME_DIR，
  # 没有就 $TMPDIR/psl-sdk-<uid>，0700、不能是软链接），文件名带 sysroot 路径的校验和：
  # 同一个 sysroot 反复 source 只用一个文件，不同 sysroot 互不覆盖，不会越积越多
  _psl_meson_dir=
  if [ -n "${XDG_RUNTIME_DIR:-}" ] && [ -d "$XDG_RUNTIME_DIR" ] && [ -w "$XDG_RUNTIME_DIR" ]; then
    _psl_meson_dir="$XDG_RUNTIME_DIR"
  else
    _psl_meson_dir="${TMPDIR:-/tmp}"; _psl_meson_dir="${_psl_meson_dir%/}/psl-sdk-$(id -u)"
    mkdir -m 700 "$_psl_meson_dir" 2>/dev/null || true
    if [ -L "$_psl_meson_dir" ] || [ ! -d "$_psl_meson_dir" ] || [ ! -O "$_psl_meson_dir" ]; then
      echo "psl-sdk env.sh: 错误: $_psl_meson_dir 不是当前用户自己的目录，没有生成 Meson 常量文件" >&2
      _psl_meson_dir=
    fi
  fi
  _psl_meson_consts=
  if [ -n "$_psl_meson_dir" ]; then
    _psl_meson_consts="$_psl_meson_dir/psl-sdk-meson-sysroot-$(printf '%s' "$PSL_SYSROOT" | cksum | cut -d' ' -f1).ini"
  fi
  if [ -n "$_psl_meson_consts" ]; then
    # Meson 的字符串用单引号：反斜杠和单引号要转义
    _psl_esc=$(printf '%s' "$PSL_SYSROOT" | sed -e 's/\\/\\\\/g' -e "s/'/\\\\'/g")
    printf "[constants]\nsysroot = '%s'\n" "$_psl_esc" > "$_psl_meson_consts"
    PSL_MESON_CROSS_ARGS="--cross-file $_psl_meson_consts --cross-file $PSL_SDK_MESON_CROSS"
  fi
  unset _psl_meson_consts _psl_meson_dir _psl_esc
  export CC CXX LDFLAGS PKG_CONFIG_SYSROOT_DIR PKG_CONFIG_LIBDIR CMAKE_TOOLCHAIN_FILE PSL_MESON_CROSS_ARGS
  command -v "${PSL_CLANG:-clang}" >/dev/null 2>&1 \
    || echo "psl-sdk env.sh: 警告: 交叉模式需要 clang（${PSL_CLANG:-clang} 不在 PATH 里）" >&2
else
  PSL_SDK_MODE=native
fi
export PSL_SDK_MODE
