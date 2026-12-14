#!/bin/sh
# 容器内执行：只同步 pico_swan 相关源码并增量编译（不跑 ctest），用于改驱动时快速迭代。
#   docker/run.sh sh /src/monado-pico/docker/rebuild.sh [ninja 目标...]
set -eu
(cd "${MONADO_SRC:-/src/monado-pico/monado}" && tar -cf - src/xrt/drivers/pico_swan src/xrt/drivers/CMakeLists.txt tests/tests_pico_swan.cpp tests/CMakeLists.txt) | tar -xf - -C /build/monado
rm -rf /build/pico-copro && mkdir -p /build/pico-copro
(cd /src/pico-copro && tar -cf - Makefile include src tests) | tar -xf - -C /build/pico-copro
find /build/pico-copro -name '*.o' -delete
if [ $# -eq 0 ]; then set -- tests_pico_swan; fi
ninja -C /build/out ${NINJA_JOBS:+-j "$NINJA_JOBS"} "$@"
