#!/bin/sh
# 容器内执行（monado-pico 的构建镜像，或 Builder VM 的 SDK 根：psl monado replay）：M4 的整条回放链路。
#   录制（脚本轨迹）→ copro-sim 回放 → pico_swan 驱动（按帧推进）→ monado-service → 房间应用
# 同一段录制回放两次并比较；再回放一段改动过的轨迹，比较应当失败。
# 前提：已用 monado-pico/docker/build.sh 或 rebuild.sh all 编好 /build/out。
# 由 simulator/tests/run.sh 调用；输出写到 /out（构建副本的 simulator/out）。
# 第二种编译方式：Docker 镜像里是 clang -O1；SDK 根里没有 clang（刻意不装），换成 gcc -O0（另一个编译器换成另一个优化级别）。
set -u
SIMSRC=/src/simulator
OUT="${OUT:-/out}"
B=/tmp/m4build
RUNTIME=/build/out/src/xrt/targets/openxr/libopenxr_monado.so
SERVICE=/build/out/src/xrt/targets/service/monado-service
SCENARIO="${SCENARIO:-$SIMSRC/scenarios/walk-look-grab.json}"
FRAMES="${FRAMES:-0}"
PSL="python3 $SIMSRC/tools/psl-sim"
RC=0
fail() { echo "FAIL: $*"; RC=1; }
# The shim uses no system headers (mini.h): clang and gcc both build it.
SHIM_CC=${SHIM_CC:-$(command -v clang || echo gcc)}
if [ -z "${ALT_CC:-}" ]; then
    if command -v clang > /dev/null 2>&1; then ALT_CC=clang; ALT_OPT=-O1; else ALT_CC=gcc; ALT_OPT=-O0; fi
fi
ALT_OPT=${ALT_OPT:--O1}
ALT="$ALT_CC$ALT_OPT"                       # clang-O1 or gcc-O0: name of the second build

rm -rf "$B"; mkdir -p "$B" "$OUT"
rm -rf "$OUT/rec" "$OUT/rec-changed" "$OUT/rec-events" "$OUT/rec-drive" "$OUT/rec-realtime" "$OUT/run-drive" \
       "$OUT/run-realtime" "$OUT/run-render" "$OUT/run1" "$OUT/run2" "$OUT/run-clang" "$OUT/run-clang-O1" "$OUT/run-gcc-O0" "$OUT/run-san" \
       "$OUT/run-changed" "$OUT/run-events1" "$OUT/run-events2"

echo "=== build: copro-sim (replay), shim, psl-room-app (second build: $ALT_CC $ALT_OPT; shim: $SHIM_CC) ==="
gcc -O2 -Wall -Wextra -Werror -DCOPRO_SIM_REPLAY -I"$SIMSRC/backend" -o "$B/copro-sim" /src/monado-pico/sim/sim.c -lm || exit 1
"$SHIM_CC" -DTARGET_GLIBC -O2 -nostdinc -ffreestanding -fno-stack-protector -fPIC -shared -o "$B/shim.so" /src/monado-pico/sim/shim.c -ldl || exit 1
# The normal build has the rendering path (Vulkan); the two variants below are headless only.
gcc -O2 -Wall -Wextra -Werror -DPSL_ROOM_APP_VULKAN -I/build/monado/src/external/openxr_includes -I"$SIMSRC/app" \
    -o "$B/psl-room-app" "$SIMSRC/app/psl-room-app.c" -lm -ldl -lvulkan || exit 1

# The same two programs built differently, for more replays of the same recording:
# by $ALT_CC at $ALT_OPT (clang -O1 in the Docker image, gcc -O0 in the SDK root), and by gcc at -O1 with ASan + UBSan.
"$ALT_CC" $ALT_OPT -Wall -Wextra -DCOPRO_SIM_REPLAY -I"$SIMSRC/backend" -o "$B/copro-sim-alt" /src/monado-pico/sim/sim.c -lm || exit 1
"$ALT_CC" $ALT_OPT -Wall -Wextra -I/build/monado/src/external/openxr_includes -I"$SIMSRC/app" \
    -o "$B/psl-room-app-alt" "$SIMSRC/app/psl-room-app.c" -lm -ldl || exit 1
SAN="-O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -fno-sanitize-recover=undefined"
gcc $SAN -Wall -Wextra -DCOPRO_SIM_REPLAY -I"$SIMSRC/backend" -o "$B/copro-sim-san" /src/monado-pico/sim/sim.c -lm || exit 1
gcc $SAN -Wall -Wextra -I/build/monado/src/external/openxr_includes -I"$SIMSRC/app" \
    -o "$B/psl-room-app-san" "$SIMSRC/app/psl-room-app.c" -lm -ldl || exit 1
COPRO_SIM="$B/copro-sim"; APP="$B/psl-room-app"
SVC_ENV=""          # extra environment for monado-service in replay()
CLOCK=frame         # PICO_SWAN_SIM_CLOCK for replay()

echo "=== python unit tests ==="
(cd "$SIMSRC" && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_*.py' 2>&1 | tail -4) || RC=1

echo "=== recordings ==="
$PSL room "$OUT/room.json" || exit 1
$PSL record "$OUT/room.json" "$SCENARIO" "$OUT/rec" || exit 1
# The changed trajectory: the grab happens later and the cup is put down somewhere else.
python3 - "$SCENARIO" "$B/changed.json" <<'PY'
import json, sys
s = json.load(open(sys.argv[1]))
done = False
def walk(steps):
    global done
    for st in steps:
        if st.get("do") == "parallel":
            for br in st["steps"]:
                walk(br)
        elif st.get("do") == "grab" and not done:
            st["dur"] = st["dur"] + 0.25
            done = True
walk(s["steps"])
assert done
s["name"] = s.get("name", "") + "-changed"
json.dump(s, open(sys.argv[2], "w"))
PY
$PSL record "$OUT/room.json" "$B/changed.json" "$OUT/rec-changed" || exit 1
# Scheduled events: tracking loss, controller disconnect, sleep / wake, thermal, throttle, IPD.
$PSL record "$OUT/room.json" "$SIMSRC/scenarios/events-tour.json" "$OUT/rec-events" || exit 1
# A recording made from a keyboard / mouse input log (scripted: nobody is at the keyboard here).
$PSL drive "$OUT/room.json" "$SIMSRC/scenarios/drive-sample.jsonl" "$OUT/rec-drive" || exit 1
# The same scenario as a realtime recording: simulation time follows the clock.
$PSL record "$OUT/room.json" "$SCENARIO" "$OUT/rec-realtime" --advance realtime || exit 1
$PSL validate "$OUT/rec" "$OUT/rec-changed" "$OUT/rec-events" "$OUT/rec-drive" "$OUT/rec-realtime" || RC=1

# replay <recording dir> <run dir> [extra psl-room-app arguments]
replay() {
    REC="$1"; RUN="$2"; D="$B/$(basename "$RUN")"; shift 2
    rm -rf "$D"; mkdir -p "$D/sim" "$D/xdg" "$RUN"; chmod 700 "$D/xdg"
    COPRO_SIM_REPLAY="$REC/replay.bin" "$COPRO_SIM" "$D/sim" "$RUN/copro-sim.transcript" 2> "$RUN/copro-sim.err" &
    SIMPID=$!
    for _ in $(seq 100); do [ -e "$D/sim/ready" ] && break; sleep 0.05; done
    [ -e "$D/sim/ready" ] || { fail "copro-sim did not start"; return 1; }
    # monado-service watches stdin and shuts down cleanly when a line arrives there (upstream has
    # no signal handler, and a background job of a script ignores SIGINT anyway). Give it a FIFO
    # that stays open until the run is over.
    mkfifo "$D/stdin"
    # shellcheck disable=SC2086
    (env $SVC_ENV XDG_RUNTIME_DIR="$D/xdg" XRT_COMPOSITOR_NULL=1 PICO_SWAN_ENABLE=1 PICO_SWAN_SOURCE=sim \
        PICO_SWAN_SIM_CLOCK="$CLOCK" PICO_SWAN_IMU=1 PICO_SWAN_SIM_LOG_DIR="$RUN" PICO_SWAN_LOG=info \
        COPRO_SIM_DIR="$D/sim" PICO_COPRO_SYSFS="$D/sim/sysfs/" \
        LD_PRELOAD="$B/shim.so" "$SERVICE" < "$D/stdin" > "$RUN/monado-service.log" 2>&1) &
    exec 9> "$D/stdin"
    for _ in $(seq 200); do [ -S "$D/xdg/pico_swan_simclock" ] && [ -S "$D/xdg/monado_comp_ipc" ] && break; sleep 0.05; done
    [ -S "$D/xdg/pico_swan_simclock" ] || { fail "no simulation clock socket"; tail -20 "$RUN/monado-service.log"; }
    XDG_RUNTIME_DIR="$D/xdg" ASAN_OPTIONS=detect_leaks=0 timeout 600 "$APP" --room "$REC/room.json" --out "$RUN" \
        --runtime "$RUNTIME" ${FRAMES:+--frames "$FRAMES"} "$@" 2> "$RUN/app.err" || fail "psl-room-app ($RUN)"
    grep -E "^psl-room-app|Sanitizer|runtime error|^XR_ERROR" "$RUN/app.err"
    grep -q -E "Sanitizer|runtime error" "$RUN/app.err" && fail "sanitizer report from psl-room-app"
    echo >&9
    for _ in $(seq 100); do pgrep -x monado-service > /dev/null || break; sleep 0.1; done
    exec 9>&-
    pkill -9 -x monado-service 2> /dev/null && fail "monado-service did not shut down when asked"
    kill "$SIMPID" 2> /dev/null; wait "$SIMPID" 2> /dev/null
    [ -s "$RUN/copro-sim.err" ] && { fail "copro-sim wrote to stderr"; head -5 "$RUN/copro-sim.err"; }
    # Side files are kept next to the run but are not streams.
    mkdir -p "$RUN/log"; mv "$RUN"/copro-sim.transcript "$RUN"/copro-sim.err "$RUN"/monado-service.log "$RUN"/app.err "$RUN/log/"
    $PSL seal "$RUN" "$REC" --backend copro-sim || fail "seal $RUN"
}

# REALTIME_LOOP=N: only the realtime replay, N times, each run kept in /out/realtime-loop/<i>
# (to see how often the realtime check fails under the load the machine has right now).
if [ -n "${REALTIME_LOOP:-}" ]; then
    rm -rf "$OUT/realtime-loop"; mkdir -p "$OUT/realtime-loop"
    CLOCK=realtime; SVC_ENV="PICO_SWAN_TIME_OFFSET_NS=7000000000"; NFAIL=0
    for i in $(seq "$REALTIME_LOOP"); do
        R="$OUT/realtime-loop/$i"
        # STALL_PROC=<process name> STALL_MS=<ms>: stop that process for STALL_MS every STALL_EVERY s (default 0.7) during
        # the run (SIGSTOP / SIGCONT), to see what a host stall of one process does to the result.
        # HOGS=<n>: n busy loops next to the run, so that threads have to wait for a processor.
        HOGPIDS=""
        for _ in $(seq "${HOGS:-0}"); do ( while :; do :; done ) & HOGPIDS="$HOGPIDS $!"; done
        STALLER=""
        if [ -n "${STALL_PROC:-}" ]; then
            ( while :; do sleep "${STALL_EVERY:-0.7}"; pkill -STOP -x "$STALL_PROC" 2> /dev/null && { sleep "$(awk "BEGIN{print ${STALL_MS:-80}/1000}")"; pkill -CONT -x "$STALL_PROC"; }; done ) &
            STALLER=$!
        fi
        replay "$OUT/rec-realtime" "$R" --frame-sleep-us 4000 > "$R.replay.txt" 2>&1
        [ -z "$STALLER" ] || { kill "$STALLER" 2> /dev/null; pkill -CONT -x "$STALL_PROC" 2> /dev/null; }
        [ -z "$HOGPIDS" ] || kill $HOGPIDS 2> /dev/null
        if $PSL check-realtime "$OUT/rec-realtime" "$R" > "$R.check.txt" 2>&1; then V=PASS; else V=FAIL; NFAIL=$((NFAIL+1)); fi
        echo "realtime run $i: $V  load $(cut -d' ' -f1-3 /proc/loadavg)  $(grep -E 'FAIL|left out' "$R.check.txt" | tr -s ' ' | paste -sd';' - | cut -c1-260)"
    done
    echo "realtime loop: $NFAIL of $REALTIME_LOOP runs failed"
    exit 0
fi

echo "=== replay 1 ==="
replay "$OUT/rec" "$OUT/run1"
echo "=== replay 2 (every frame 3 ms slower on the host) ==="
replay "$OUT/rec" "$OUT/run2" --frame-sleep-us 3000
echo "=== replay 3 (copro-sim and psl-room-app built by $ALT_CC $ALT_OPT) ==="
COPRO_SIM="$B/copro-sim-alt"; APP="$B/psl-room-app-alt"
replay "$OUT/rec" "$OUT/run-$ALT"
echo "=== replay 4 (copro-sim and psl-room-app built by gcc -O1 with ASan + UBSan) ==="
COPRO_SIM="$B/copro-sim-san"; APP="$B/psl-room-app-san"
replay "$OUT/rec" "$OUT/run-san"
COPRO_SIM="$B/copro-sim"; APP="$B/psl-room-app"
echo "=== replay of the changed trajectory ==="
replay "$OUT/rec-changed" "$OUT/run-changed"

echo "=== replays of the scheduled-events recording ==="
# Restart tracking after 1 s of low confidence (default 10 s), so the sleep in the recording
# triggers the driver's restart: it has to happen in the same frame every time.
SVC_ENV="PICO_SWAN_RESTART_MS=1000"
replay "$OUT/rec-events" "$OUT/run-events1"
replay "$OUT/rec-events" "$OUT/run-events2" --frame-sleep-us 2000
SVC_ENV=""
grep -q '"tracking_restart"' "$OUT/run-events1/drv_events.jsonl" || fail "the driver did not restart tracking during the sleep"

echo "=== replay of the recording made from an input log ==="
replay "$OUT/rec-drive" "$OUT/run-drive"

echo "=== replay with the room drawn through OpenXR (Vulkan session, null compositor) ==="
replay "$OUT/rec" "$OUT/run-render" --render --shot-every 20
ls "$OUT/run-render/shots" | wc -l | sed 's/^/eye images written: /'

echo "=== realtime replay (takes as long as the recording) ==="
# The driver works as on hardware here (reader thread, prediction). It is told the clock
# offset copro-sim uses, as the time_sync driver would tell it on the device.
CLOCK=realtime; SVC_ENV="PICO_SWAN_TIME_OFFSET_NS=7000000000"
replay "$OUT/rec-realtime" "$OUT/run-realtime" --frame-sleep-us 4000
CLOCK=frame; SVC_ENV=""

echo "=== camera frames of the room (layout of the Stage B camera directory) ==="
gcc -O2 -Wall -Wextra -Werror -o "$B/psl-camrender" "$SIMSRC/render/psl-camrender.c" || exit 1
"$ALT_CC" $ALT_OPT -Wall -Wextra -o "$B/psl-camrender-alt" "$SIMSRC/render/psl-camrender.c" || exit 1
rm -rf "$OUT/camera"
$PSL camera "$OUT/rec" "$OUT/camera" --every 4 --renderer "$B/psl-camrender" || fail "camera rendering"
$PSL camera "$OUT/rec" "$B/camera-again" --every 4 --renderer "$B/psl-camrender" > /dev/null || fail "camera rendering (again)"
$PSL camera "$OUT/rec" "$B/camera-alt" --every 4 --renderer "$B/psl-camrender-alt" > /dev/null || fail "camera rendering ($ALT_CC $ALT_OPT)"
diff -rq "$OUT/camera" "$B/camera-again" > /dev/null && echo "rendered twice: identical" || fail "two renderings differ"
diff -rq "$OUT/camera" "$B/camera-alt" > /dev/null && echo "gcc -O2 and $ALT_CC $ALT_OPT renderers: identical" || fail "gcc -O2 and $ALT_CC $ALT_OPT renderings differ"
echo "sha256 of all camera files: $(cat "$OUT/camera"/* | sha256sum | cut -c1-16)"
# Stage B's own reader (read-only use of its tool) must accept the directory.
if [ -f /src/stageb-qemu/userspace/tools/mr-camgen.py ]; then
    python3 /src/stageb-qemu/userspace/tools/mr-camgen.py expect "$OUT/camera" --eye L --frame 101 --panel 320x240 --point 160,120 \
        | grep -q '"camframe": 51' && echo "mr-camgen.py reads the directory: display frame 101 uses camera frame 51" \
        || fail "mr-camgen.py does not read the camera directory as expected"
fi

echo "=== driver / back end summary (run 1) ==="
grep -E "simulation clock|created with|devices \(|ERROR|WARN" "$OUT/run1/log/monado-service.log" | head -12
grep -E "SIM replay|TRK tracking|TRK service|output|SIM stop|sensor" "$OUT/run1/log/copro-sim.transcript" | head -34
echo "--- scheduled events seen by the back end and by the driver (events run 1) ---"
grep -E "SIM replay scenario" "$OUT/run-events1/log/copro-sim.transcript"
cut -c1-150 "$OUT/run-events1/drv_events.jsonl"

echo "=== compare: same recording twice (must be identical) ==="
$PSL compare "$OUT/run1" "$OUT/run2" || fail "two replays of the same recording differ"
$PSL compare "$OUT/run1" "$OUT/run-$ALT" || fail "the $ALT_CC $ALT_OPT replay differs"
$PSL compare "$OUT/run1" "$OUT/run-san" || fail "the sanitizer replay differs"
$PSL compare "$OUT/run1" "$OUT/run-render" || fail "the rendering replay observed something else than the headless one"
$PSL compare "$OUT/run-events1" "$OUT/run-events2" || fail "two replays of the scheduled-events recording differ"
echo "=== check: observed values against the recording ==="
$PSL check "$OUT/rec-events" "$OUT/run-events1" || fail "the scheduled-events run does not match its recording"
$PSL check "$OUT/rec-drive" "$OUT/run-drive" || fail "the input-log run does not match its recording"
$PSL check "$OUT/rec" "$OUT/run1" || fail "run 1 does not match its recording"
$PSL check "$OUT/rec-changed" "$OUT/run-changed" || fail "the changed run does not match its own recording"
echo "=== realtime: observed values against the trajectory, within tolerances ==="
if ! $PSL check-realtime "$OUT/rec-realtime" "$OUT/run-realtime"; then
    fail "the realtime run is outside the tolerances"
    # keep the run: the next run overwrites run-realtime
    K="$OUT/run-realtime-failed-$(date -u +%Y%m%dT%H%M%S)"; cp -R "$OUT/run-realtime" "$K"; echo "kept the failing realtime run in $K"
fi
echo "=== images: what the rendering run drew against the reference renderer ==="
$PSL check-render "$OUT/rec" "$OUT/run-render" || fail "the rendered eye images do not match the reference"
echo "=== IMU samples of a frame: none missing in the normal runs; flagged when they do not arrive ==="
# The driver waits after each step until the IMU samples of the frame were read, and writes an
# imu_incomplete event when they do not come. Normal runs must not have one. Negative case: the
# driver is told the sensors run at 2 kHz, the recording has 1 kHz, so most frames stay short.
for r in run1 run2 run-events1; do
    grep -q imu_incomplete "$OUT/$r/drv_events.jsonl" && fail "$r: the driver reported missing IMU samples"
done
OLD_SVC_ENV="$SVC_ENV"; OLD_FRAMES="${FRAMES:-}"
SVC_ENV="$SVC_ENV PICO_SWAN_IMU_RATE=2000 PICO_SWAN_SIM_IMU_WAIT_MS=20"; FRAMES=40
replay "$OUT/rec" "$OUT/run-imu-short"
SVC_ENV="$OLD_SVC_ENV"; FRAMES="$OLD_FRAMES"
N=$(grep -c imu_incomplete "$OUT/run-imu-short/drv_events.jsonl")
if [ "$N" -ge 1 ]; then echo "expected failure: ok ($N of 40 frames flagged imu_incomplete)"; else fail "missing IMU samples were not flagged"; fi
echo "=== negative: changed trajectory against the original (must FAIL) ==="
# A negative case passes only when the tool ran and reported a mismatch (exit status 1).
expect_mismatch() {
    WHAT="$1"; shift
    "$@" > "$B/neg.txt" 2>&1; E=$?
    grep -E "FAIL|=>" "$B/neg.txt" | head -4
    if [ "$E" = 1 ]; then echo "expected failure: ok ($WHAT)"; else fail "$WHAT: exit status $E, expected a reported mismatch"; cat "$B/neg.txt"; fi
}
expect_mismatch "changed trajectory vs original run" $PSL compare "$OUT/run1" "$OUT/run-changed"
expect_mismatch "changed run vs original recording" $PSL check "$OUT/rec" "$OUT/run-changed"
# Same inputs, outputs tampered with: one event of run 2 moved by a frame.
rm -rf "$B/tampered"; cp -R "$OUT/run2" "$B/tampered"
python3 - "$B/tampered" <<'PY'
import json, sys
p = sys.argv[1] + "/events.jsonl"
lines = open(p).read().splitlines()
i = next(k for k, l in enumerate(lines) if '"grab"' in l)
e = json.loads(lines[i]); e["frame"] += 1
lines[i] = json.dumps(e, separators=(",", ":"))
open(p, "w").write("\n".join(lines) + "\n")
PY
$PSL seal "$B/tampered" "$OUT/rec" --backend copro-sim > /dev/null
expect_mismatch "one event moved by a frame" $PSL compare "$OUT/run1" "$B/tampered"

# Images: a frame where the cup is held, replaced by the picture of a frame where it is not.
rm -rf "$B/shots-swapped"; cp -R "$OUT/run-render" "$B/shots-swapped"
cp "$OUT/run-render/shots/shot-000240-L.ppm" "$B/shots-swapped/shots/shot-000300-L.ppm"
expect_mismatch "an eye image from another frame" $PSL check-render "$OUT/rec" "$B/shots-swapped"

[ "$RC" = 0 ] && echo "M4 replay: ALL OK" || echo "M4 replay: FAILED"
exit $RC
