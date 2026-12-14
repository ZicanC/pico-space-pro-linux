#!/bin/sh
# 容器内执行（monado-pico 的构建镜像，或 Builder VM 的 SDK 根；/build/out 已经编好）：给 QEMU 客体准备测试程序和录制，并在容器里
# 用同样的程序、同样的参数回放一遍作为对照（null 合成器）。由 tests/qemu/run-qemu.sh 调用。
#   /out/share/sim/bin/      copro-sim（能回放）、shim.so、psl-room-app（带渲染）—— 客体里用的就是这三个文件
#   /out/share/sim/rec, rec-changed, plan.env
#   /out/ref-run/            容器里的对照运行（已 seal）
set -eu
SIMSRC=/src/simulator; OUT=/out; BIN=$OUT/share/sim/bin
PSL="python3 -B $SIMSRC/tools/psl-sim"
EYE_SIZE="${EYE_SIZE:-222x480}"
SCENARIO="${SCENARIO:-quick-grab}"      # simulator/scenarios/<名字>.json
rm -rf "$OUT/share/sim" "$OUT/ref-run"; mkdir -p "$BIN"
gcc -O2 -Wall -Wextra -Werror -DCOPRO_SIM_REPLAY -I"$SIMSRC/backend" -o "$BIN/copro-sim" /src/monado-pico/sim/sim.c -lm
# 垫片不用系统头文件（mini.h），clang 和 gcc 都能编：Docker 镜像里用 clang，Builder VM 的 SDK 根里没有 clang，用 gcc
SHIM_CC=${SHIM_CC:-$(command -v clang || echo gcc)}
"$SHIM_CC" -DTARGET_GLIBC -O2 -nostdinc -ffreestanding -fno-stack-protector -fPIC -shared -o "$BIN/shim.so" /src/monado-pico/sim/shim.c -ldl
gcc -O2 -Wall -Wextra -Werror -DPSL_ROOM_APP_VULKAN -I/build/monado/src/external/openxr_includes -I"$SIMSRC/app" \
    -o "$BIN/psl-room-app" "$SIMSRC/app/psl-room-app.c" -lm -ldl -lvulkan

$PSL room "$OUT/share/sim/room.json"
$PSL record "$OUT/share/sim/room.json" "$SIMSRC/scenarios/$SCENARIO.json" "$OUT/share/sim/rec"
# The changed trajectory: the grab takes 0.1 s longer.
python3 - "$SIMSRC/scenarios/$SCENARIO.json" /tmp/changed.json <<'PY'
import json, sys
s = json.load(open(sys.argv[1]))
g = next(st for st in s["steps"] if st.get("do") == "grab")
g["dur"] += 0.1
s["name"] += "-changed"
json.dump(s, open(sys.argv[2], "w"))
PY
$PSL record "$OUT/share/sim/room.json" /tmp/changed.json "$OUT/share/sim/rec-changed"
$PSL validate "$OUT/share/sim/rec" "$OUT/share/sim/rec-changed"
# Frames to stop on for a screenshot: while the cup is gazed at, while it is held, after it was put down.
python3 - "$OUT/share/sim/rec" "$EYE_SIZE" > "$OUT/share/sim/plan.env" <<'PY'
import json, sys
ev = [json.loads(l) for l in open(sys.argv[1] + "/expect_events.jsonl")]
frames = json.load(open(sys.argv[1] + "/manifest.json"))["frames"]
f = lambda t: next(e["frame"] for e in ev if e["type"] == t)
gaze, grab, rel = f("gaze_enter"), f("grab"), f("release")
hold = [gaze + (grab - gaze) // 2, grab + (rel - grab) // 2, min(frames, rel + 6)]
print("EYE_SIZE=%s" % sys.argv[2])
print("HOLD_FRAMES=%s" % ",".join(map(str, hold)))
print("SHOT_FRAMES=%s" % ",".join(str(k) for k in range(5, frames + 1, 5)))
PY
cat "$OUT/share/sim/plan.env"
. "$OUT/share/sim/plan.env"

echo "=== reference replay in this container (null compositor) ==="
D=/tmp/ref; RUN=$OUT/ref-run; rm -rf $D; mkdir -p $D/sim $D/xdg "$RUN"; chmod 700 $D/xdg
COPRO_SIM_REPLAY="$OUT/share/sim/rec/replay.bin" "$BIN/copro-sim" $D/sim $D/transcript &
SIMPID=$!
for _ in $(seq 100); do [ -e $D/sim/ready ] && break; sleep 0.05; done
mkfifo $D/stdin
(env XDG_RUNTIME_DIR=$D/xdg XRT_COMPOSITOR_NULL=1 PICO_SWAN_ENABLE=1 PICO_SWAN_SOURCE=sim PICO_SWAN_SIM_CLOCK=frame \
    PICO_SWAN_IMU=1 PICO_SWAN_SIM_LOG_DIR="$RUN" COPRO_SIM_DIR=$D/sim PICO_COPRO_SYSFS=$D/sim/sysfs/ \
    LD_PRELOAD="$BIN/shim.so" /build/out/src/xrt/targets/service/monado-service < $D/stdin > $D/service.log 2>&1) &
exec 9> $D/stdin
for _ in $(seq 200); do [ -S $D/xdg/pico_swan_simclock ] && [ -S $D/xdg/monado_comp_ipc ] && break; sleep 0.05; done
XDG_RUNTIME_DIR=$D/xdg "$BIN/psl-room-app" --room "$OUT/share/sim/rec/room.json" --out "$RUN" --render \
    --eye-size "$EYE_SIZE" --shot-frames "$SHOT_FRAMES,$HOLD_FRAMES" \
    --runtime /build/out/src/xrt/targets/openxr/libopenxr_monado.so 2> $D/app.err | grep "^psl-room-app"
echo >&9
for _ in $(seq 100); do pgrep -x monado-service > /dev/null || break; sleep 0.1; done
exec 9>&-
kill $SIMPID 2> /dev/null; wait $SIMPID 2> /dev/null || true
$PSL seal "$RUN" "$OUT/share/sim/rec" --backend copro-sim
$PSL check "$OUT/share/sim/rec" "$RUN" | tail -1
$PSL check-render "$OUT/share/sim/rec" "$RUN" | tail -3
