#!/usr/bin/env bash
# 用 simulator 的 psl-sim 生成回放场景用的录制。simulator/ 只读使用，不改它。
#   out/recordings/room.json            psl-sim room 生成的房间文件
#   out/recordings/desk-drag/           tests/scenarios/desk-drag.json 的录制
#   out/recordings/desk-drag-changed/   同一段轨迹，只把右手拖动的终点右移 5 厘米（反向用例用）
#   out/recordings/shell-tour/          外壳场景：tests/shell/tour.py 算出来的一段看和捏的操作，和它的计划 plan.json（哪一帧应该有什么）；
#                                       lake.bgra、studio.bgra 是环境“湖边”“摄影棚”的整张图（tests/shell/scenery.c），判定画面时用
#   out/recordings/walk-away/           tests/scenarios/walk-away.json 的录制：人走开 0.95 米（环境和安全圈的场景用）
# 日志 logs/recordings.log
source "$(dirname "$0")/../env.sh"
[ -f "$PSL_WORK/simulator/tools/psl-sim" ] || die "缺少 ${PSL_WORK}/simulator"
REC="$OUT_DIR/recordings"; rm -rf "$REC"; mkdir -p "$REC"
# 录制脚本（容器和 Builder VM 共用）：/sim（simulator，只读）、/sc（场景，只读）、/ts（tests/shell，只读）、/src（src/psl-spaced，只读）、/rec（输出）
RECORD_SH='
set -euo pipefail
export PYTHONDONTWRITEBYTECODE=1
P="python3 -B /sim/tools/psl-sim"
$P room /rec/room.json
$P record /rec/room.json /sc/desk-drag.json /rec/desk-drag
python3 -B - <<PY
import json
s = json.load(open("/sc/desk-drag.json"))
n = 0
for st in s["steps"]:
    if st.get("do") == "carry" and st.get("effector") == "hand_right":
        st["to"][0] += 0.05; n += 1
assert n == 1
s["name"] += "-changed"
json.dump(s, open("/tmp/changed.json", "w"))
PY
$P record /rec/room.json /tmp/changed.json /rec/desk-drag-changed
PSL_SIM_DIR=/sim python3 -B /ts/tour.py /tmp
$P record /rec/room.json /tmp/shell-tour.json /rec/shell-tour
$P record /rec/room.json /sc/walk-away.json /rec/walk-away
$P validate /rec/desk-drag /rec/desk-drag-changed /rec/shell-tour /rec/walk-away
cp /tmp/shell-tour-plan.json /rec/shell-tour/plan.json
cc -std=c11 -O2 -I/src /ts/scenery.c /src/environment.c -lm -o /tmp/scenery
for e in lake studio; do /tmp/scenery $e /rec/shell-tour/$e.bgra; done
'
if [ "$PSL_BUILD_BACKEND" != docker ]; then
  # M5.8：在 Builder VM 的一次性 chroot 里跑（glibc 的 libm）。直接在 Mac 上跑 psl-sim 也能用，但 macOS 的 libm 在三角函数上
  # 和 glibc 差最后一位（实测最大 5.6e-17），录制就不逐字节相同了
  builder_run --no-caches --name desktop-recordings -v "$PSL_WORK/simulator:/sim:ro" -v "$DESK_DIR/tests/scenarios:/sc:ro" \
    -v "$DESK_DIR/tests/shell:/ts:ro" -v "$DESK_DIR/src/psl-spaced:/src:ro" -v "$REC:/rec:out" -- bash -c "$RECORD_SH" 2>&1 | tee "$LOG_DIR/recordings.log"
  [ -f "$REC/desk-drag/replay.bin" ] && [ -f "$REC/desk-drag-changed/replay.bin" ] && [ -f "$REC/shell-tour/plan.json" ] && [ -f "$REC/shell-tour/studio.bgra" ] && [ -f "$REC/walk-away/replay.bin" ]
  exit
fi
tools_image
docker run --rm --name "$NAME_PREFIX-record" --platform "$DOCKER_PLATFORM" \
  -v "$PSL_WORK/simulator:/sim:ro" -v "$DESK_DIR/tests/scenarios:/sc:ro" -v "$DESK_DIR/tests/shell:/ts:ro" -v "$DESK_DIR/src/psl-spaced:/src:ro" -v "$REC:/rec" "$TOOLS_IMAGE" bash -c "$RECORD_SH" 2>&1 | tee "$LOG_DIR/recordings.log"
[ -f "$REC/desk-drag/replay.bin" ] && [ -f "$REC/desk-drag-changed/replay.bin" ] && [ -f "$REC/shell-tour/plan.json" ] && [ -f "$REC/shell-tour/studio.bgra" ] && [ -f "$REC/walk-away/replay.bin" ]
