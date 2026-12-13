#!/bin/bash
# 编译 M5.10 客体 Vulkan 样例（vkgpu-sample）。两种用法：
#   1. Builder VM 里（M5.8 的标准做法，当前目录 WORK 只读，结果写 $PSL_OUT）：
#        tools/workspace.py psl builder job --start --collect gpu/samples/bin simulator/gpu/samples/build.sh
#   2. 任何有 gcc、glslang、vulkan-headers、vulkan-icd-loader 的 Arch Linux ARM 环境：
#        PSL_OUT=/tmp/out simulator/gpu/samples/build.sh
# 着色器在这里用 glslangValidator 编成 SPIR-V 头文件，嵌进可执行文件（客体里不需要着色器编译器）。
set -euo pipefail
: "${PSL_OUT:?设 PSL_OUT（输出目录）}"
HERE=$(cd "$(dirname "$0")" && pwd)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
for s in mix.comp fill.vert fill.frag; do
  glslangValidator -V --target-env vulkan1.1 --vn "${s//./_}" -o "$TMP/$s.h" "$HERE/shaders/$s" >/dev/null
done
gcc -std=c11 -O2 -Wall -Wextra -Werror -I"$TMP" -o "$PSL_OUT/vkgpu-sample" "$HERE/vkgpu-sample.c" -lvulkan
{
  gcc --version | head -n1
  glslangValidator --version | head -n1
  pacman -Q vulkan-headers vulkan-icd-loader glslang 2>/dev/null || true
} > "$PSL_OUT/toolchain.txt"
(cd "$PSL_OUT" && sha256sum vkgpu-sample > SHA256SUMS)
cat "$PSL_OUT/SHA256SUMS"
