#!/usr/bin/env bash
# 把 run-vivian.sh 连跑 N 遍（默认 4），每遍的 summary.log / base.txt 留在 simulator/out/qemu/vivian-repeat/<i>/，
# 最后打一张表：每遍“两个后端相同的流数”“重复回放相同的流数”、imu_incomplete 的帧数、模型拒收 IMU 的行数。
#   从仓库根： tools/workspace.py run simulator/tests/qemu/repeat-vivian.sh [N]
# 镜像用 QEMU_IMAGE（建议给镜像号 sha256:…）。有一遍不是 8/8 就以非零退出，并把那一遍的 DIFF / FAIL 行打出来。
# 2026-12-14 起随 run-vivian.sh 退役：默认只打印替代命令，PSL_SIM_RUNNER=docker 时照旧连跑容器版。
set -uo pipefail
if [ "${PSL_SIM_RUNNER:-}" != docker ]; then
  cat >&2 <<'MSG'
repeat-vivian.sh 随 run-vivian.sh 退役，默认不再运行（要 Docker）。不用 Docker 的替代：把下面这条连跑 N 遍，
每遍的结论在构建副本（WORK）的 devtools/out/simtest/<run_id>/record.json（psl simtest 自己就比较同一次里的两次回放）：
  for i in 1 2 3 4; do tools/workspace.py psl simtest --backend vivian-qemu --scenario backend-tour || break; done
仍要原来的容器版：PSL_SIM_RUNNER=docker tools/workspace.py run simulator/tests/qemu/repeat-vivian.sh [N]
MSG
  exit 2
fi
HERE="$(cd "$(dirname "$0")" && pwd -P)"; SIM_DIR="$(cd "$HERE/../.." && pwd -P)"
N=${1:-4}; V="$SIM_DIR/out/qemu/vivian"; REP="$SIM_DIR/out/qemu/vivian-repeat"
mkdir -p "$REP"; first=1; bad=0
for d in "$REP"/*; do [[ ${d##*/} =~ ^[0-9]*$ ]] && first=$((first + 1)); done
for i in $(seq "$first" $((first + N - 1))); do
  "$HERE/run-vivian.sh" > "$REP/$i.log" 2>&1; rc=$?
  mkdir -p "$REP/$i"; cp "$V/summary.log" "$V/base.txt" "$REP/$i/" 2>/dev/null
  last=$(tail -1 "$V/summary.log" 2>/dev/null)
  inc=$(grep -c "帧等不到" "$V/summary.log"); incbad=$(grep "帧等不到" "$V/summary.log" | grep -vc "：0 帧等不到")
  drop=$(cat "$V"/transcript-device*.txt 2>/dev/null | grep -c "imu-not-taken")
  line="run $i: rc=$rc $(echo "$last" | grep -o 'backends:[^ ]*') $(echo "$last" | grep -o 'repeat:[^ ]*') imu_incomplete_runs=$incbad/$inc model_imu_not_taken_lines=$drop image=$(grep qemu-image "$V/base.txt" | cut -d' ' -f3 | cut -c1-19)"
  echo "$line" | tee -a "$REP/table.txt"
  if ! echo "$last" | grep "backends:8/8:- repeat:8/8:-" >/dev/null; then bad=$((bad+1)); grep -E "^(DIFF|FAIL)" "$V/summary.log" | cut -c1-300; fi
done
echo "repeat-vivian: $bad of $N runs were not 8/8 + 8/8"
[ $bad = 0 ]
