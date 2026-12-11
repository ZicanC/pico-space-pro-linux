#!/bin/sh
# 容器内执行：用合成数据源启动 monado-service（null 合成器，无显示），运行几秒后检查日志。
#   docker/run.sh sh /src/monado-pico/docker/run-service.sh [秒数]
set -u
SECS="${1:-6}"
export XDG_RUNTIME_DIR=/tmp/xdg; mkdir -p "$XDG_RUNTIME_DIR"; chmod 700 "$XDG_RUNTIME_DIR"
export XRT_COMPOSITOR_NULL=1
export PICO_SWAN_ENABLE=1
export PICO_SWAN_SOURCE="${PICO_SWAN_SOURCE:-synthetic}"
export PICO_SWAN_LOG="${PICO_SWAN_LOG:-debug}"
export PROBER_LOG=info XRT_LOG=info
OUT=/build/out
echo "=== monado-cli probe ==="
"$OUT/src/xrt/targets/cli/monado-cli" probe 2>&1 | grep -v "^\s*$" | sed -n "1,60p"
echo "=== monado-service (${SECS}s) ==="
# monado-service 会对 stdin 做 epoll，/dev/null 不行，所以接一个管道
sleep "$((SECS + 10))" | "$OUT/src/xrt/targets/service/monado-service" > /tmp/service.log 2>&1 &
PID=$!
sleep 2
echo "--- monado-ctl ---"
"$OUT/src/xrt/targets/ctl/monado-ctl" 2>&1 | tail -15
sleep "$((SECS - 2))"
if kill -0 "$PID" 2>/dev/null; then echo "service still running after ${SECS}s: OK"; ALIVE=1; else echo "service exited early"; ALIVE=0; fi
# 正常退出：SIGINT，最多等 10 秒（驱动销毁时会发 STOP）
SVC=$(pgrep -x monado-service || true)
[ -n "$SVC" ] && kill -INT $SVC 2>/dev/null
for _ in $(seq 100); do pgrep -x monado-service >/dev/null || break; sleep 0.1; done
if pgrep -x monado-service >/dev/null; then echo "service did not exit after SIGINT, killing"; pkill -9 -x monado-service; else echo "service exited after SIGINT"; fi
kill "$PID" 2>/dev/null; wait "$PID" 2>/dev/null
echo "--- service log ---"
cat /tmp/service.log
[ "$ALIVE" = 1 ]
