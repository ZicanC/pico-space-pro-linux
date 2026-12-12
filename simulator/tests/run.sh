#!/bin/sh
# M4 模拟回放测试的宿主入口：在 monado-pico 的构建容器里跑 tests/in-container.sh。
# 从仓库根执行： tools/workspace.py run simulator/tests/run.sh [build]
#   build   先用当前的 Monado 源码树（含 pico_swan 驱动）重新编一遍再跑
# 结果和日志在构建副本的 simulator/out/（不入库）。
# 环境变量：MONADO_SRC（容器内路径，默认 /src/monado-pico/monado）、SCENARIO、FRAMES。
set -eu
HERE="$(cd "$(dirname "$0")/.." && pwd)"          # work/simulator
WORK="$(cd "$HERE/.." && pwd)"
mkdir -p "$HERE/out"
ENVARGS="-v $HERE/out:/out"
[ -n "${MONADO_SRC:-}" ] && ENVARGS="$ENVARGS -e MONADO_SRC=$MONADO_SRC"
[ -n "${SCENARIO:-}" ] && ENVARGS="$ENVARGS -e SCENARIO=$SCENARIO"
[ -n "${FRAMES:-}" ] && ENVARGS="$ENVARGS -e FRAMES=$FRAMES"
export EXTRA_DOCKER_ARGS="$ENVARGS"
if [ "${1:-}" = build ]; then
  sh "$WORK/monado-pico/docker/run.sh" sh /src/monado-pico/docker/rebuild.sh all
fi
sh "$WORK/monado-pico/docker/run.sh" sh /src/simulator/tests/in-container.sh 2>&1 | tee "$HERE/out/m4-replay.log"
grep -q "^M4 replay: ALL OK" "$HERE/out/m4-replay.log"
