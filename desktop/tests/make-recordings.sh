#!/usr/bin/env bash
# 用 simulator 的 psl-sim 生成回放场景用的录制。simulator/ 只读使用，不改它。
#   out/recordings/room.json            psl-sim room 生成的房间文件
#   out/recordings/desk-drag/           tests/scenarios/desk-drag.json 的录制
#   out/recordings/desk-drag-changed/   同一段轨迹，只把右手拖动的终点右移 5 厘米（反向用例用）
# 日志 logs/recordings.log
source "$(dirname "$0")/../env.sh"
[ -f "$PSL_WORK/simulator/tools/psl-sim" ] || die "缺少 ${PSL_WORK}/simulator"
tools_image
REC="$OUT_DIR/recordings"; rm -rf "$REC"; mkdir -p "$REC"
docker run --rm --name "$NAME_PREFIX-record" --platform "$DOCKER_PLATFORM" \
  -v "$PSL_WORK/simulator:/sim:ro" -v "$DESK_DIR/tests/scenarios:/sc:ro" -v "$REC:/rec" "$TOOLS_IMAGE" bash -c '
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
$P validate /rec/desk-drag /rec/desk-drag-changed
' 2>&1 | tee "$LOG_DIR/recordings.log"
[ -f "$REC/desk-drag/replay.bin" ] && [ -f "$REC/desk-drag-changed/replay.bin" ]
