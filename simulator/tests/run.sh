#!/bin/sh
# M4 模拟回放测试的宿主入口：跑 tests/in-container.sh（录制 → copro-sim 回放 → pico_swan → monado-service → 房间应用）。
# 从仓库根执行： tools/workspace.py run simulator/tests/run.sh [build]
#   build   先用当前的 Monado 源码树（含 pico_swan 驱动）重新编一遍再跑
# 结果和日志在构建副本的 simulator/out/（不入库）。
# 环境变量：MONADO_SRC（容器内路径，默认 /src/monado-pico/monado）、SCENARIO、FRAMES；
#   REALTIME_LOOP=N 只把实时回放连跑 N 遍（每遍留在 out/realtime-loop/<i>），统计实时检查失败几次。
#   PSL_SIM_RUNNER  builder（默认）：Builder VM 的 SDK 根（psl monado replay，不用 Docker；Monado 的构建目录是
#                   psl monado test 用的那个 vol）；docker：原来的 monado-pico-build 容器（docker/run.sh，和 CI 的镜像同源）
set -eu
HERE="$(cd "$(dirname "$0")/.." && pwd)"          # work/simulator
WORK="$(cd "$HERE/.." && pwd)"
mkdir -p "$HERE/out"
RUNNER="${PSL_SIM_RUNNER:-builder}"
case "$RUNNER" in
  builder)
    # SCENARIO 等环境变量由 psl monado replay 原样传进 SDK 根
    if [ "${1:-}" = build ]; then set -- --build; else set --; fi
    python3 "$WORK/devtools/bin/psl" monado replay "$@" 2>&1 | tee "$HERE/out/m4-replay.log"
    ;;
  docker)
    ENVARGS="-v $HERE/out:/out"
    [ -n "${MONADO_SRC:-}" ] && ENVARGS="$ENVARGS -e MONADO_SRC=$MONADO_SRC"
    [ -n "${SCENARIO:-}" ] && ENVARGS="$ENVARGS -e SCENARIO=$SCENARIO"
    [ -n "${FRAMES:-}" ] && ENVARGS="$ENVARGS -e FRAMES=$FRAMES"
    [ -n "${REALTIME_LOOP:-}" ] && ENVARGS="$ENVARGS -e REALTIME_LOOP=$REALTIME_LOOP"
    [ -n "${HOGS:-}" ] && ENVARGS="$ENVARGS -e HOGS=$HOGS"
    [ -n "${STALL_PROC:-}" ] && ENVARGS="$ENVARGS -e STALL_PROC=$STALL_PROC -e STALL_MS=${STALL_MS:-80} -e STALL_EVERY=${STALL_EVERY:-0.7}"
    export EXTRA_DOCKER_ARGS="$ENVARGS"
    if [ "${1:-}" = build ]; then
      sh "$WORK/monado-pico/docker/run.sh" sh /src/monado-pico/docker/rebuild.sh all
    fi
    sh "$WORK/monado-pico/docker/run.sh" sh /src/simulator/tests/in-container.sh 2>&1 | tee "$HERE/out/m4-replay.log"
    ;;
  *) echo "PSL_SIM_RUNNER=${RUNNER}：只能是 builder 或 docker" >&2; exit 2 ;;
esac
grep -q "^M4 replay: ALL OK" "$HERE/out/m4-replay.log"
