#!/bin/sh
# 容器内执行：pico-copro 自身的检查。
#   (1) make check（主机单元测试），gcc + ASan/UBSan 再跑一遍；
#   (2) 启动 copro-sim，用 copro-cli 经垫片启动手柄 / 手势 / tracker / 眼动 / 键盘服务并读出模拟数据。
#   docker/run.sh sh /src/monado-pico/docker/run-copro-sim.sh
set -eu
B=/tmp/pc; S=/tmp/pcsim; SIMDIR=/tmp/pcsimdir
# 垫片不用系统头文件（mini.h），clang 和 gcc 都能编：Docker 镜像里用 clang，Builder VM 的 SDK 根（psl monado test）没有 clang，用 gcc
SHIM_CC=${SHIM_CC:-$(command -v clang || echo gcc)}
rm -rf "$B" "$S" "$SIMDIR"; mkdir -p "$B" "$S" "$SIMDIR"
(cd /src/pico-copro && tar -cf - Makefile include src tests tools) | tar -xf - -C "$B"
find "$B" -name '*.o' -delete
RC=0
echo "=== pico-copro make check (gcc, -Werror) ==="
make -s -C "$B" clean
make -s -C "$B" check CFLAGS="-O2 -g -Werror" || RC=1
echo "=== pico-copro make check (gcc, ASan + UBSan) ==="
make -s -C "$B" clean
make -s -C "$B" check CFLAGS="-O1 -g -fsanitize=address,undefined -fno-sanitize-recover=undefined" \
  LDLIBS="-fsanitize=address,undefined" || RC=1
make -s -C "$B" clean
make -s -C "$B" copro-cli CFLAGS="-O2 -g -Werror"

cp /src/monado-pico/sim/sim.c /src/monado-pico/sim/shim.c /src/monado-pico/sim/mini.h /src/monado-pico/sim/proto.h "$S/"
gcc -O2 -Wall -Wextra -Werror -o "$S/copro-sim" "$S/sim.c" -lm
"$SHIM_CC" -DTARGET_GLIBC -O2 -nostdinc -ffreestanding -fno-stack-protector -fPIC -shared -o "$S/shim.so" "$S/shim.c" -ldl
COPRO_SIM_POSE_HZ=200 "$S/copro-sim" "$SIMDIR" /tmp/pcsim.transcript &
SIMPID=$!
for _ in $(seq 100); do [ -e "$SIMDIR/ready" ] && break; sleep 0.05; done
[ -e "$SIMDIR/ready" ] || { echo "copro-sim did not start"; exit 1; }
export COPRO_SIM_DIR="$SIMDIR" PICO_COPRO_SYSFS="$SIMDIR/sysfs/"
for svc in controller hand tracker eye keyboard; do
  echo "=== copro-cli $svc 2 (copro-sim) ==="
  LD_PRELOAD="$S/shim.so" timeout 30 "$B/copro-cli" "$svc" 2 > /tmp/cli.out 2>&1 || RC=1
  cat /tmp/cli.out
  grep -q "^start: ok" /tmp/cli.out || { echo "FAIL: $svc did not start"; RC=1; }
  [ "$(grep -c -E "^(controller|keyboard)\[|^hand |^tracker |^eye " /tmp/cli.out)" -ge 2 ] || { echo "FAIL: no $svc data"; RC=1; }
done
kill "$SIMPID"; wait "$SIMPID" 2>/dev/null || true
echo "=== copro-sim transcript (services) ==="
grep -E "NS lookup|create-data-channel|TRK service|dofae|first-data|queue-created|SIM stop" /tmp/pcsim.transcript
[ "$RC" = 0 ] && echo "pico-copro checks: OK" || echo "pico-copro checks: FAILED"
exit $RC
