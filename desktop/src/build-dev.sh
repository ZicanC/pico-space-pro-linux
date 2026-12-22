#!/bin/bash
# 在 psl-sdk 容器里把 psl-spaced、psl-spacectl 和 psl-shell 编到指定目录（开发用；正式构建走 pkgs/psl-desktop/PKGBUILD，两处的编译选项相同）。
# 用法：build-dev.sh <源码目录 desktop/src> <输出目录>
set -euo pipefail
SRC=${1:?}; OUT=${2:?}; mkdir -p "$OUT/gen"
P=/usr/share/wayland-protocols/staging
FLAGS=(-std=c11 -Wall -Wextra -Werror "-I$OUT/gen")
# 每个协议一个头文件和一个 .c；virtual-keyboard、wlr-virtual-pointer、input-method v2 不在 wayland-protocols 里，接口描述放在 src/protocols/
for x in "$P/ext-image-capture-source/ext-image-capture-source-v1" "$P/ext-image-copy-capture/ext-image-copy-capture-v1" \
         "$P/ext-foreign-toplevel-list/ext-foreign-toplevel-list-v1" "$SRC/protocols/virtual-keyboard-unstable-v1" \
         "$SRC/protocols/wlr-virtual-pointer-unstable-v1" "$SRC/protocols/input-method-unstable-v2"; do
  b=$(basename "$x")
  wayland-scanner client-header "$x.xml" "$OUT/gen/$b-client-protocol.h"
  wayland-scanner private-code "$x.xml" "$OUT/gen/$b-protocol.c"
done
G=$OUT/gen
# shellcheck disable=SC2046,SC2086
cc ${CFLAGS:--O2 -g} "${FLAGS[@]}" -o "$OUT/psl-spaced" "$SRC/psl-spaced/psl-spaced.c" "$SRC/psl-spaced/shell_core.c" \
   "$SRC/shell-proto/shell_proto.c" "$G/ext-image-capture-source-v1-protocol.c" "$G/ext-image-copy-capture-v1-protocol.c" \
   "$G/ext-foreign-toplevel-list-v1-protocol.c" "$G/virtual-keyboard-unstable-v1-protocol.c" "$G/wlr-virtual-pointer-unstable-v1-protocol.c" \
   $(pkg-config --cflags --libs wayland-client openxr vulkan) -lm
# shellcheck disable=SC2086
cc ${CFLAGS:--O2 -g} "${FLAGS[@]}" -o "$OUT/psl-spacectl" "$SRC/psl-spacectl/psl-spacectl.c"
# shellcheck disable=SC2046,SC2086
cc ${CFLAGS:--O2 -g} "${FLAGS[@]}" -o "$OUT/psl-shell" "$SRC"/psl-shell/*.c "$SRC/shell-proto/shell_proto.c" \
   "$G/virtual-keyboard-unstable-v1-protocol.c" "$G/input-method-unstable-v2-protocol.c" \
   $(pkg-config --cflags --libs cairo pangocairo librsvg-2.0 json-c libsystemd wayland-client xkbcommon) -lm
