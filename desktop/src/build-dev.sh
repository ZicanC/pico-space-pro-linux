#!/bin/bash
# 在 psl-sdk 容器里把 psl-spaced 和 psl-spacectl 编到指定目录（开发用；正式构建走 pkgs/psl-desktop/PKGBUILD，两处的编译选项相同）。
# 用法：build-dev.sh <源码目录 desktop/src> <输出目录>
set -euo pipefail
SRC=${1:?}; OUT=${2:?}; mkdir -p "$OUT/gen"
P=/usr/share/wayland-protocols/staging
for x in ext-image-capture-source/ext-image-capture-source-v1 ext-image-copy-capture/ext-image-copy-capture-v1 ext-foreign-toplevel-list/ext-foreign-toplevel-list-v1; do
  b=$(basename "$x")
  wayland-scanner client-header "$P/$x.xml" "$OUT/gen/$b-client-protocol.h"
  wayland-scanner private-code "$P/$x.xml" "$OUT/gen/$b-protocol.c"
done
# 虚拟键盘协议（wlroots 的 virtual-keyboard-unstable-v1）不在 wayland-protocols 里，接口描述放在 src/protocols/
wayland-scanner client-header "$SRC/protocols/virtual-keyboard-unstable-v1.xml" "$OUT/gen/virtual-keyboard-unstable-v1-client-protocol.h"
wayland-scanner private-code "$SRC/protocols/virtual-keyboard-unstable-v1.xml" "$OUT/gen/virtual-keyboard-unstable-v1-protocol.c"
# shellcheck disable=SC2046
cc ${CFLAGS:--O2 -g} -std=c11 -Wall -Wextra -Werror -I"$OUT/gen" -o "$OUT/psl-spaced" "$SRC/psl-spaced/psl-spaced.c" "$OUT"/gen/*-protocol.c \
   $(pkg-config --cflags --libs wayland-client openxr vulkan) -lm
cc ${CFLAGS:--O2 -g} -std=c11 -Wall -Wextra -Werror -o "$OUT/psl-spacectl" "$SRC/psl-spacectl/psl-spacectl.c"
