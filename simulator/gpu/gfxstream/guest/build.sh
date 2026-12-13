#!/bin/bash
# Build the gfxstream route's own guest probe (vkext-probe) in the Builder VM:
#   tools/workspace.py psl builder job --collect gpu/gfxstream/bin simulator/gpu/gfxstream/guest/build.sh
# or in any Arch Linux ARM environment with gcc, vulkan-headers, vulkan-icd-loader: PSL_OUT=/tmp/out …/build.sh
set -euo pipefail
: "${PSL_OUT:?设 PSL_OUT（输出目录）}"
HERE=$(cd "$(dirname "$0")" && pwd)
gcc -std=c11 -O2 -Wall -Wextra -Werror -o "$PSL_OUT/vkext-probe" "$HERE/vkext-probe.c" -lvulkan
{ gcc --version | head -n1; pacman -Q vulkan-headers vulkan-icd-loader 2>/dev/null || true; } > "$PSL_OUT/toolchain.txt"
(cd "$PSL_OUT" && sha256sum vkext-probe > SHA256SUMS)
cat "$PSL_OUT/SHA256SUMS"
