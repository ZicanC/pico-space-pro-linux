#!/bin/sh
# 容器内执行：用 ASan + UBSan 单独编译 tests_pico_swan（/build/asan，跑完即删），跑两种配置；
# 再起 copro-sim 跑 [sim]。前提：已运行过 docker/build.sh（/build/monado、/build/pico-copro 是最新源码）。
#   docker/run.sh sh /src/monado-pico/docker/run-asan.sh
set -u
A=/build/asan
# 垫片不用系统头文件（mini.h），clang 和 gcc 都能编：Docker 镜像里用 clang，Builder VM 的 SDK 根（psl monado test）没有 clang，用 gcc
SHIM_CC=${SHIM_CC:-$(command -v clang || echo gcc)}
SAN="-fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=undefined"
rm -rf "$A"
cmake -S /build/monado -B "$A" -G Ninja -DCMAKE_BUILD_TYPE=Debug -DBUILD_TESTING=ON \
  -DXRT_BUILD_DRIVER_PICO_SWAN=ON -DPICO_COPRO_DIR=/build/pico-copro \
  -DCMAKE_C_FLAGS="$SAN" -DCMAKE_CXX_FLAGS="$SAN" -DCMAKE_EXE_LINKER_FLAGS="-fsanitize=address,undefined" \
  > /tmp/asan-cmake.log 2>&1 || { tail -30 /tmp/asan-cmake.log; exit 1; }
ninja -C "$A" ${NINJA_JOBS:+-j "$NINJA_JOBS"} tests_pico_swan > /tmp/asan-ninja.log 2>&1 || { tail -60 /tmp/asan-ninja.log; rm -rf "$A"; exit 1; }
grep -i "warning" /tmp/asan-ninja.log | grep -i pico | head -20
T="$A/tests/tests_pico_swan"
export ASAN_OPTIONS=detect_leaks=1:abort_on_error=0 UBSAN_OPTIONS=print_stacktrace=1
RC=0
filter() { grep -E "ERROR: AddressSanitizer|LeakSanitizer|runtime error|SUMMARY|test cases|assertions|All tests passed|FAILED" || true; }
echo "== ASan+UBSan: tests_pico_swan (default)"
"$T" > /tmp/asan1.log 2>&1 || RC=1
filter < /tmp/asan1.log
echo "== ASan+UBSan: tests_pico_swan (PICO_SWAN_PREDICT=monado PICO_SWAN_DISPLAY_MODE=dpu)"
PICO_SWAN_PREDICT=monado PICO_SWAN_DISPLAY_MODE=dpu "$T" > /tmp/asan2.log 2>&1 || RC=1
filter < /tmp/asan2.log
if [ -f /ddc/left.yaml ]; then
  echo "== ASan+UBSan: tests_pico_swan [ddc-real]"
  PICO_SWAN_DDC_REAL_DIR=/ddc "$T" "[ddc-real]" > /tmp/asan3.log 2>&1 || RC=1
  filter < /tmp/asan3.log
fi

echo "== ASan+UBSan: tests_pico_swan [sim] against copro-sim"
S=/tmp/asansim; SIMDIR=/tmp/asansimdir
rm -rf "$S" "$SIMDIR"; mkdir -p "$S" "$SIMDIR"
cp /src/monado-pico/sim/sim.c /src/monado-pico/sim/shim.c /src/monado-pico/sim/mini.h /src/monado-pico/sim/proto.h "$S/"
gcc -O1 -g $SAN -Wall -Wextra -o "$S/copro-sim" "$S/sim.c" -lm
"$SHIM_CC" -DTARGET_GLIBC -O2 -nostdinc -ffreestanding -fno-stack-protector -fPIC -shared -o "$S/shim.so" "$S/shim.c" -ldl
COPRO_SIM_POSE_HZ=500 "$S/copro-sim" "$SIMDIR" /tmp/asansim.transcript 2> /tmp/asansim.err &
SIMPID=$!
for _ in $(seq 100); do [ -e "$SIMDIR/ready" ] && break; sleep 0.05; done
# The shim is preloaded in front of the ASan runtime, hence verify_asan_link_order=0.
COPRO_SIM_DIR="$SIMDIR" PICO_COPRO_SYSFS="$SIMDIR/sysfs/" PICO_SWAN_SOURCE=sim PICO_SWAN_ENABLE=1 \
  ASAN_OPTIONS="$ASAN_OPTIONS:verify_asan_link_order=0" LD_PRELOAD="$S/shim.so" \
  "$T" "[sim]" > /tmp/asan4.log 2>&1 || RC=1
filter < /tmp/asan4.log
kill "$SIMPID"; wait "$SIMPID" 2>/dev/null
echo "copro-sim (itself built with ASan+UBSan) stderr lines: $(wc -l < /tmp/asansim.err)"
head -20 /tmp/asansim.err
[ -s /tmp/asansim.err ] && RC=1

rm -rf "$A"
[ "$RC" = 0 ] && echo "ASan/UBSan: no reports" || echo "ASan/UBSan: PROBLEMS (see above)"
exit $RC
