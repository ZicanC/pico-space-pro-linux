#!/bin/bash
# 把 psl-spaced、psl-spacectl 和 psl-shell 编到指定目录。正式构建（pkgs/psl-desktop/PKGBUILD）、测试和模拟器的调试模式用的都是它。
# 用法：build-dev.sh <源码目录 desktop/src> <输出目录>。编译选项可以用 CFLAGS 换。
set -euo pipefail
SRC=${1:?}; OUT=${2:?}; rm -rf "$OUT/obj"; mkdir -p "$OUT/gen" "$OUT"/obj/psl-{spaced,spacectl,shell}
P=/usr/share/wayland-protocols; G=$OUT/gen
# 每个协议一个头文件和一个 .c；virtual-keyboard、wlr-virtual-pointer、input-method v2 不在 wayland-protocols 里，接口描述放在 src/protocols/
for x in "$P/staging/ext-image-capture-source/ext-image-capture-source-v1" "$P/staging/ext-image-copy-capture/ext-image-copy-capture-v1" \
         "$P/staging/ext-foreign-toplevel-list/ext-foreign-toplevel-list-v1" "$P/stable/xdg-shell/xdg-shell" \
         "$SRC/protocols/virtual-keyboard-unstable-v1" "$SRC/protocols/wlr-virtual-pointer-unstable-v1" \
         "$SRC/protocols/input-method-unstable-v2"; do
  b=$(basename "$x")
  wayland-scanner client-header "$x.xml" "$G/$b-client-protocol.h"
  wayland-scanner private-code "$x.xml" "$G/$b-protocol.c"
done
SPACED_LIBS="wayland-client openxr vulkan"
SHELL_LIBS="cairo pangocairo librsvg-2.0 json-c libsystemd wayland-client wayland-cursor xkbcommon"
sources() { local p=$1 f; shift; for f in "$@"; do printf '%s\n' "$p" "$f"; done; }

export OUT CFLAGS="${CFLAGS:--O2 -g}"
# shellcheck disable=SC2086
C="-std=c11 -Wall -Wextra -Werror -I$G $(pkg-config --cflags $SPACED_LIBS $SHELL_LIBS)"; export C
# 每个 .c 编成一个 .o，有几个核就同时编几个；最大的排在最前面
# shellcheck disable=SC2016
{
  sources psl-spaced "$SRC/psl-spaced/psl-spaced.c" "$SRC/psl-spaced/shell_core.c" "$SRC/psl-spaced/shell_motion.c" "$SRC/psl-spaced/flat.c" "$SRC/psl-spaced/surround.c" "$SRC/psl-spaced/environment.c" "$SRC/shell-proto/shell_proto.c" \
    "$G"/{ext-image-capture-source-v1,ext-image-copy-capture-v1,ext-foreign-toplevel-list-v1,xdg-shell,virtual-keyboard-unstable-v1,wlr-virtual-pointer-unstable-v1}-protocol.c
  sources psl-shell "$SRC"/psl-shell/*.c "$SRC/psl-spaced/environment.c" "$SRC/shell-proto/shell_proto.c" \
    "$G"/{virtual-keyboard-unstable-v1,input-method-unstable-v2,xdg-shell}-protocol.c
  sources psl-spacectl "$SRC/psl-spacectl/psl-spacectl.c"
} | xargs -n 2 -P "$(nproc)" sh -c 'cc $CFLAGS $C -c -o "$OUT/obj/$0/$(basename "$1" .c).o" "$1"'
# shellcheck disable=SC2046,SC2086
{
  cc $CFLAGS -o "$OUT/psl-spaced" "$OUT"/obj/psl-spaced/*.o $(pkg-config --libs $SPACED_LIBS) -lm -pthread
  cc $CFLAGS -o "$OUT/psl-shell" "$OUT"/obj/psl-shell/*.o $(pkg-config --libs $SHELL_LIBS) -lm
  cc $CFLAGS -o "$OUT/psl-spacectl" "$OUT"/obj/psl-spacectl/*.o
}
