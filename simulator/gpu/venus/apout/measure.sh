#!/bin/bash
# AP 输出分解（gpu-venus.md 8.6）的一次测量：profile-gpu.py（Venus）用指定的 QEMU，宿主侧记录（instrument.py 编的
# QEMU 写 PSL_APOUT_TRACE），客体侧记录（就绪后 DELAY 秒把 aptrace.sh 放进共享目录的 cmd/）。
#   simulator/gpu/venus/apout/measure.sh <链路 bypass|dpu|mr> <QEMU 二进制> <标签> [DELAY 秒，默认 40]
# 结果：WORK/gpu/venus/apout/<标签>/（host.txt、aptrace.txt、cmd-aptrace.out、prof.log、info.txt），
# profile 目录照常在 WORK/simulator/out/interactive/profile/*-<标签>。分析：analyse.py <结果目录> <profile 目录>。
# 交互模式的共享目录只有一个：已经有 QEMU、profile-gpu、displaytest 或交互会话在跑时拒绝开始（它们的就绪文件和 cmd/
# 会被这里改动）。剩余空间少于 15 GiB 不开始。
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../../../.." && pwd)
if [ -d "$REPO/gpu/venus" ]; then WORK=$REPO; else WORK=${PSL_WORK:-$(cd "$REPO/../pico-space-linux-build.nosync/work" && pwd)}; fi
LINK=${1:?链路}; Q=${2:?QEMU 二进制}; TAG=${3:?标签}; DELAY=${4:-40}
busy=$(pgrep -fl 'qemu-system-aarch64|profile-gpu\.py|psl displaytest|psl interactive|simulator/interactive/' 2>/dev/null | grep -v "^$$ " || true)
if [ -n "$busy" ]; then
  echo "已经有别的运行在用模拟器（共享目录只有一个），不开始：" >&2
  echo "$busy" >&2
  exit 1
fi
O=$WORK/gpu/venus/apout/$TAG; mkdir -p "$O"
free=$(df -g / | awk 'NR==2{print $4}'); [ "$free" -lt 15 ] && { echo "剩余空间只有 ${free} GiB，不开始"; exit 1; }
SH=$WORK/simulator/out/interactive/share
rm -f "$SH/results/ready.txt" "$SH/results/cmd-aptrace.out" 2>/dev/null
echo "== $TAG $LINK $(date +%T) load $(uptime | sed 's/.*averages*: //')" | tee "$O/info.txt"
(
  for _ in $(seq 1 900); do [ -f "$SH/results/ready.txt" ] && break; sleep 1; done
  sleep "$DELAY"
  cp "$HERE/aptrace.sh" "$SH/cmd/aptrace.sh" && echo "tracer dropped $(date +%T)" >> "$O/info.txt"
  for _ in $(seq 1 120); do [ -f "$SH/results/cmd-aptrace.out" ] && break; sleep 1; done
  cp "$SH/results/cmd-aptrace.out" "$SH/results/aptrace.txt" "$O/" 2>/dev/null
  echo "tracer collected $(date +%T)" >> "$O/info.txt"
) &
WATCH=$!
cd "$WORK" || exit 1
PSL_VENUS_QEMU=$Q PSL_APOUT_TRACE=$O/host.txt python3 simulator/gpu/venus/profile-gpu.py --gpu venus --link "$LINK" \
  --seconds "${SECS:-30}" --tag "$TAG" > "$O/prof.log" 2>&1
echo "exit=$? $(date +%T)" | tee -a "$O/info.txt"
kill $WATCH 2>/dev/null
grep -E '结果目录' "$O/prof.log" | tail -1 >> "$O/info.txt"
