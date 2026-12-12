#!/bin/bash
# 交互式模拟器的客体程序（copro-sim、垫片、输入桥 psl-simdrive），在 Builder VM 里编译（M5.8）。
# 由 psl builder job 运行：当前目录是 WORK（只读），结果写进 $PSL_OUT。
#   tools/workspace.py psl builder job --start --collect simulator/out/interactive/bin simulator/interactive/build-guest.sh
# 编译参数和原来 monado-pico-build 容器里的一样；Builder VM 和桌面镜像都是 Arch Linux ARM，glibc 同一系。
set -euo pipefail
: "${PSL_OUT:?由 psl builder job 运行}"
S=monado-pico/sim
gcc -O2 -Wall -Wextra -Werror -o "$PSL_OUT/copro-sim" "$S/sim.c" -lm
clang -DTARGET_GLIBC -O2 -nostdinc -ffreestanding -fno-stack-protector -fPIC -shared \
  -o "$PSL_OUT/shim.so" "$S/shim.c" -ldl
gcc -O2 -Wall -Wextra -Werror -o "$PSL_OUT/psl-simdrive" simulator/interactive/psl-simdrive.c -lm
{ gcc --version | head -n1; clang --version | head -n1; } > "$PSL_OUT/toolchain.txt"
(cd "$PSL_OUT" && sha256sum copro-sim shim.so psl-simdrive > SHA256SUMS)
echo "built: $(cat "$PSL_OUT/SHA256SUMS" | wc -l) programs"
