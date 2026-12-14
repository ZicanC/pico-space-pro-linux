#!/bin/sh
# 容器内执行：编译 copro-sim（monado-pico/sim 的扩展副本）和 shim，启动模拟器，
# 然后 (1) 跑隐藏测试 tests_pico_swan "[sim]"，(2) 用 sim 数据源启动 monado-service。
# 前提：已运行过 docker/build.sh（/build/out 存在）。SIM_SERVICE=0 时只跑 (1)。monado-service 的 null 合成器要 Vulkan
# 驱动：Docker 镜像里是 mesa-vulkan-drivers，Builder VM 的 SDK 根里是阶段 A rootfs 带的 vulkan-swrast，都是 lavapipe
# （psl monado test --sim 两部分都跑）。
#   docker/run.sh sh /src/monado-pico/docker/run-sim.sh
set -eu
S=/build/sim; SIMDIR=/tmp/simdir
# 垫片不用系统头文件（mini.h），clang 和 gcc 都能编：Docker 镜像里用 clang，Builder VM 的 SDK 根（psl monado test）没有 clang，用 gcc
SHIM_CC=${SHIM_CC:-$(command -v clang || echo gcc)}
rm -rf "$S" "$SIMDIR"; mkdir -p "$S" "$SIMDIR"
cp /src/monado-pico/sim/sim.c /src/monado-pico/sim/shim.c /src/monado-pico/sim/mini.h /src/monado-pico/sim/proto.h "$S/"
gcc -O2 -Wall -Wextra -o "$S/copro-sim" "$S/sim.c" -lm
"$SHIM_CC" -DTARGET_GLIBC -O2 -nostdinc -ffreestanding -fno-stack-protector -fPIC -shared -o "$S/shim.so" "$S/shim.c" -ldl

COPRO_SIM_POSE_HZ="${COPRO_SIM_POSE_HZ:-500}" "$S/copro-sim" "$SIMDIR" /tmp/sim.transcript &
SIMPID=$!
for _ in $(seq 100); do [ -e "$SIMDIR/ready" ] && break; sleep 0.05; done
[ -e "$SIMDIR/ready" ] || { echo "copro-sim did not start"; exit 1; }

export COPRO_SIM_DIR="$SIMDIR" PICO_COPRO_SYSFS="$SIMDIR/sysfs/"
export PICO_SWAN_SOURCE=sim PICO_SWAN_ENABLE=1
RC=0
echo "=== tests_pico_swan [sim] ==="
LD_PRELOAD="$S/shim.so" /build/out/tests/tests_pico_swan "[sim]" > /tmp/test-sim.log 2>&1 || RC=1
cat /tmp/test-sim.log
if [ "${SIM_SERVICE:-1}" = 1 ]; then
echo "=== monado-service with sim source ==="
LD_PRELOAD="$S/shim.so" sh /src/monado-pico/docker/run-service.sh 6 > /tmp/svc-sim.log 2>&1 || RC=1
echo "--- summary ---"
sed -n "/=== monado-service/,\$p" /tmp/svc-sim.log | grep -E "Selected|created with|devices \(|service started|not available|IPD|DDC|distortion|still running|exited|killing|ERROR|WARN" | head -40
echo "--- full output ---"
cat /tmp/svc-sim.log
fi

kill "$SIMPID"; wait "$SIMPID" 2>/dev/null || true
echo "=== copro-sim transcript (tracking-related) ==="
grep -E "NS lookup|create-data-channel|TRK cmd|tracking (started|stopped)|TRK service|dofae|lens-info|first-pose|first-data|queue-created|SIM stop|no-queue|bad" /tmp/sim.transcript | tail -90
exit $RC
