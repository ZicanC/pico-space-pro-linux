#!/bin/sh
# 容器内执行：复制源码 -> 配置 -> 编译 -> 测试。由 docker/run.sh 调用：
#   docker/run.sh sh /src/monado-pico/docker/build.sh [cmake 额外参数...]
set -eu
rm -rf /build/monado /build/pico-copro
mkdir -p /build/monado /build/pico-copro
# Monado（含 pico_swan 修改）；不复制 .git 以外的构建产物。MONADO_SRC 可指向另一份打过补丁的源码树。
(cd "${MONADO_SRC:-/src/monado-pico/monado}" && tar --exclude=./.git -cf - .) | tar -xf - -C /build/monado
# pico-copro 只复制源码（不改原目录）
(cd /src/pico-copro && tar -cf - Makefile include src tests) | tar -xf - -C /build/pico-copro
find /build/pico-copro -name '*.o' -delete
cmake -S /build/monado -B /build/out -G Ninja \
  -DCMAKE_BUILD_TYPE=RelWithDebInfo \
  -DBUILD_TESTING=ON \
  -DXRT_BUILD_DRIVER_PICO_SWAN=ON \
  -DPICO_COPRO_DIR=/build/pico-copro \
  "$@"
# NINJA_JOBS：ninja 的并行数（不设时 ninja 按 CPU 数；Builder VM 内存小，psl monado test 按内存设）
ninja -C /build/out ${NINJA_JOBS:+-j "$NINJA_JOBS"}
(cd /build/out && ctest --output-on-failure)
