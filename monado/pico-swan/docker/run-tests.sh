#!/bin/sh
# 容器内执行：分别以两种配置运行 tests_pico_swan，并在挂载了 /ddc（只读，用户自己设备的 DDC 表）时
# 运行隐藏的 [ddc-real] 格式核对（只打印汇总数字）。由 docker/run.sh 调用：
#   EXTRA_DOCKER_ARGS="-v <ddc 目录>:/ddc:ro" docker/run.sh sh /src/monado-pico/docker/run-tests.sh
set -u
T=/build/out/tests/tests_pico_swan
RC=0
echo "== tests_pico_swan (default: vendor prediction, bypass display)"
"$T" || RC=1
echo "== tests_pico_swan (PICO_SWAN_PREDICT=monado PICO_SWAN_DISPLAY_MODE=dpu)"
PICO_SWAN_PREDICT=monado PICO_SWAN_DISPLAY_MODE=dpu "$T" || RC=1
if [ -f /ddc/left.yaml ]; then
	echo "== tests_pico_swan [ddc-real] against /ddc"
	# sh 没有 pipefail，管道的退出码是 grep 的：先把输出收进变量（不落盘），退出码单独记，再只打印汇总行
	OUT=$(PICO_SWAN_DDC_REAL_DIR=/ddc "$T" "[ddc-real]" -s 2>&1) || RC=1
	printf '%s\n' "$OUT" | grep -E "^ddc-real|test cases|assertions|FAILED" || true
fi
exit $RC
