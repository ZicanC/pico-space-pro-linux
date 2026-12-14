#!/usr/bin/env bash
# provision（psl install / restore / simdev）的全部测试，一条命令按顺序跑完。只用模拟设备；不接触真机。
#
# 用法: provision/tests/run-all.sh [--no-qemu] [--no-docker] [--help]
#   --no-qemu     跳过 qemu-e2e.sh（QEMU 里启动安装后的 super，最慢的一项）
#   --no-docker   跳过需要 Docker 的项。默认的运行方式（builder）下没有这样的项；PSL_PROVISION_RUNNER=docker 时
#                 跳过 lp-crosscheck、qemu-e2e
# 环境变量:
#   PSL_PYTHON    跑单元测试的解释器（默认 /usr/bin/python3，没有就用 python3）
#   PSL_PROVISION_RUNNER  builder（默认）：lp-crosscheck、qemu-e2e 的 Linux 工具在 Builder VM 的 SDK 根里，QEMU 在宿主上
#                 原生运行，不用 Docker；docker：原来的容器（psl-sdk、psl-emu-qemu 镜像）
#   其余环境变量原样传给各个脚本（PSL_STAGEA、PSL_LP_IMAGE、PSL_E2E_* …，见各脚本开头的说明）
#
# 顺序:
#   1. unit-lp / unit-avb / unit-simdev / unit-provision   tests/unit/test_{lp,avb,simdev,provision}.py
#   2. lp-crosscheck     psl/lp.py 与 AOSP lpmake / lpdump / lpunpack、stageA psl-tool 交叉验证（SDK 根或容器）
#   3. avb-crosscheck    psl/avb.py 与 AOSP avbtool / mkbootimg / unpack_bootimg 交叉验证（不用容器；
#                        要工作区里有 tools/avb、tools/mkbootimg 这两份 AOSP 脚本，没有就记 SKIP）
#   4. qemu-e2e          安装 → QEMU 启动 PSL → 还原 → QEMU 回退到 Android（SDK 根 + 宿主 QEMU，或容器）
# 日志: logs/provision/run-all-<时间戳>.log（各项的完整输出 + 最后的 PASS/FAIL/SKIP 汇总表）
# 退出码: 有任何一项 FAIL 就非 0。某一项因为环境不满足（没有 Builder VM、QEMU、docker、镜像、stageA 产物）而没法跑也算 FAIL：
#         要跳过就显式用 --no-qemu / --no-docker。
set -uo pipefail
DEVTOOLS="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
T="$DEVTOOLS/provision/tests"
NO_QEMU=0; NO_DOCKER=0
for a in "$@"; do
  case "$a" in
    --no-qemu) NO_QEMU=1;;
    --no-docker) NO_DOCKER=1;;
    -h|--help) sed -n '2,23p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0;;
    *) echo "错误: 未知参数 $a" >&2; exit 2;;
  esac
done
if [ -z "${PSL_PYTHON:-}" ]; then
  if [ -x /usr/bin/python3 ]; then PSL_PYTHON=/usr/bin/python3; else PSL_PYTHON=python3; fi
fi
export PSL_PYTHON
: "${PSL_PROVISION_RUNNER:=builder}"; export PSL_PROVISION_RUNNER
SKIP_DOCKER=0; [ "$NO_DOCKER" = 1 ] && [ "$PSL_PROVISION_RUNNER" = docker ] && SKIP_DOCKER=1
TS="$(date -u +%Y%m%dT%H%M%SZ)"
LOG_DIR="$DEVTOOLS/logs/provision"; mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/run-all-$TS.log"
scrub() { if command -v perl >/dev/null 2>&1; then perl -pe 'BEGIN { $| = 1 } s/\Q$ENV{HOME}\E/~/g'; else cat; fi; }   # 日志里不留家目录
exec > >(scrub | tee "$LOG") 2>&1

NAMES=(); STATES=(); TIMES=(); NOTES=()
record() { NAMES+=("$1"); STATES+=("$2"); TIMES+=("$3"); NOTES+=("$4"); }
# run 名称 命令...   退出码 0 = PASS，其它 = FAIL；备注取输出里最后一行“像总结”的话
run() {
  local name=$1 t0 rc note out; shift
  printf '\n==================== %s ====================\n$ %s\n' "$name" "$*"
  out="$(mktemp)"; t0=$(date +%s)
  ( cd "$DEVTOOLS" && "$@" ) 2>&1 | tee "$out"; rc=${PIPESTATUS[0]}
  note=$(grep -E '^Ran [0-9]+ tests?|^(OK|FAILED)( \(.*\))?$|PASS=[0-9]+ FAIL=[0-9]+|项检查，|^== 结果：|^环境不满足|^错误[:：]' "$out" | tail -n 3 | tr '\n' ' ' | sed 's/  */ /g; s/ $//')
  rm -f "$out"
  if [ "$rc" = 0 ]; then record "$name" PASS "$(( $(date +%s) - t0 ))" "$note"
  else record "$name" FAIL "$(( $(date +%s) - t0 ))" "退出码 ${rc}：$note"; fi
}
skip() { printf '\n==================== %s ====================\nSKIP: %s\n' "$1" "$2"; record "$1" SKIP 0 "$2"; }

echo "# provision run-all $TS  python=$("$PSL_PYTHON" -c 'import sys; print(sys.version.split()[0])')  runner=$PSL_PROVISION_RUNNER no-qemu=$NO_QEMU no-docker=$NO_DOCKER"

for m in lp avb simdev provision; do
  run "unit-$m" "$PSL_PYTHON" -m unittest discover -s tests/unit -p "test_$m.py"
done
if [ "$SKIP_DOCKER" = 1 ]; then skip lp-crosscheck "--no-docker"; else run lp-crosscheck "$T/lp-crosscheck.sh"; fi
WORK_ROOT="${PSL_WORK:-$(cd "$DEVTOOLS/.." && pwd)}"
if [ -f "$WORK_ROOT/tools/avb/avbtool.py" ] && [ -f "$WORK_ROOT/tools/mkbootimg/mkbootimg.py" ]; then
  run avb-crosscheck bash "$T/avb-crosscheck.sh"
else
  skip avb-crosscheck "工作区里没有 tools/avb、tools/mkbootimg（AOSP 的 avbtool / mkbootimg 脚本）"
fi
if [ "$SKIP_DOCKER" = 1 ]; then skip qemu-e2e "--no-docker"
elif [ "$NO_QEMU" = 1 ]; then skip qemu-e2e "--no-qemu"
else run qemu-e2e "$T/qemu-e2e.sh"; fi

printf '\n==================== 汇总 ====================\n'
printf '%-5s %-16s %7s  %s\n' 结果 项目 用时 备注
nf=0; np=0; ns=0
for i in "${!NAMES[@]}"; do
  printf '%-5s %-16s %6ss  %s\n' "${STATES[$i]}" "${NAMES[$i]}" "${TIMES[$i]}" "${NOTES[$i]}"
  case "${STATES[$i]}" in PASS) np=$((np+1));; FAIL) nf=$((nf+1));; SKIP) ns=$((ns+1));; esac
done
printf '\n结果：%d 项，PASS %d，FAIL %d，SKIP %d\n日志：logs/provision/run-all-%s.log\n' "${#NAMES[@]}" "$np" "$nf" "$ns" "$TS"
sleep 0.3
[ "$nf" = 0 ]
