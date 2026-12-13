#!/bin/bash
# 客体里由 psl-comptest.service 运行（root；入口是 compositor 的测试包，simulator 只提供这个脚本）。
# 参数：场景名（内核命令行 psl.comptest=<场景>）：sim-window | sim-lease。
#
# 做的事：把宿主共享目录里的测试程序和录制拿进来 → 给 psl-copro-sim.service 和 monado.service 写运行时的
# drop-in / 环境文件（回放录制、按帧推进）→ 图形会话就绪后以 psl 用户跑 psl-room-app --render，经合成器上屏 →
# 应用停在指定的帧上时请宿主对 QEMU 的显示输出截屏 → 收齐运行目录和日志。同一段录制回放两次，再回放一段改过的。
# 通过与否由宿主侧判定（tests/qemu/run-qemu.sh）。向宿主发信号 = 往控制台打一行 "PSL-COMPTEST ..."。
set -u
SC=${1:-}
SHARE=/run/psl-comptest; RES=$SHARE/results; SIM=$SHARE/sim; RT=/run/user/1000
OPT=/opt/psl-sim; WORK=/run/psl-sim
mkdir -p "$RES"
say() { echo "PSL-COMPTEST $*"; }
uenv() { setpriv --reuid=1000 --regid=1000 --init-groups env HOME=/home/psl USER=psl XDG_RUNTIME_DIR=$RT DBUS_SESSION_BUS_ADDRESS=unix:path=$RT/bus "$@"; }
uctl() { uenv systemctl --user "$@"; }
wd() { uctl show-environment 2>/dev/null | sed -n 's/^WAYLAND_DISPLAY=//p'; }
as_psl() { uenv env SWAYSOCK=$RT/sway-ipc.sock WAYLAND_DISPLAY="$(wd)" "$@"; }
wait_until() {
  local t=$1 what=$2 i=0; shift 2
  while ! "$@" >/dev/null 2>&1; do
    i=$((i+1)); [ $i -ge "$t" ] && { say "timeout $what (${t}s)"; return 1; }
    sleep 1
  done
  say "reached $what (${i}s)"
}
shot() { rm -f "$RES/ack-$1"; say "shot $1"; wait_until 300 "ack-$1" test -e "$RES/ack-$1"; }
session_ready() { [ "$(uctl is-active psl-session.target)" = active ] && grep -q '^PSL_HMD_IS_OUTPUT=' $RT/psl-compositor/state.env; }
monado_stopped() { [ "$(uctl is-active monado.service)" != active ]; }

# shellcheck disable=SC1091
. "$SIM/plan.env"          # EYE_SIZE, HOLD_FRAMES, SHOT_FRAMES（宿主按录制的预期事件定的）

say "start $SC kernel=$(uname -r) eye=$EYE_SIZE hold=$HOLD_FRAMES"
# 测试程序：能回放的 copro-sim、认 /dev/copro_sensor 的垫片、带渲染的房间应用（宿主的构建容器里编的）
mkdir -p $OPT $WORK; cp "$SIM"/bin/* $OPT/; chmod 755 $OPT/*
cp -R "$SIM/rec" "$SIM/rec-changed" $WORK/; chown -R 1000:1000 $WORK
{ ldd $OPT/psl-room-app; ldd $OPT/copro-sim; } > "$RES/ldd.txt" 2>&1
ls /usr/lib/libopenxr_loader.so* /etc/xdg/openxr/1/active_runtime.json > "$RES/openxr-loader.txt" 2>&1

# psl-copro-sim.service：换成能回放的那个程序，录制从环境文件里来（运行时的 drop-in，不改包里的单元）
mkdir -p /run/systemd/system/psl-copro-sim.service.d
cat > /run/systemd/system/psl-copro-sim.service.d/30-replay.conf <<E
[Service]
EnvironmentFile=-$WORK/copro-sim.env
ExecStart=
ExecStart=$OPT/copro-sim /run/copro-sim $WORK/copro-sim.transcript
E
systemctl daemon-reload

if wait_until 1200 "session" session_ready; then
  as_psl swaymsg -t get_outputs -r > "$RES/outputs.json" 2>"$RES/outputs.err"
  cp $RT/psl-compositor/state.env "$RES/state.env" 2>/dev/null
fi
systemctl is-system-running > "$RES/system-state.txt" 2>&1

# replay <名字> <录制目录名> <要停住截屏的帧，逗号分隔，可空>
replay() {
  local name=$1 rec=$WORK/$2 hold=$3 run=$WORK/$1 log=$RES/app-$1.log since f n0 args
  mkdir -p "$run/hold"; chown -R 1000:1000 "$run"
  echo "COPRO_SIM_REPLAY=$rec/replay.bin" > $WORK/copro-sim.env
  systemctl restart psl-copro-sim.service
  say "copro-sim $name $(systemctl is-active psl-copro-sim.service)"
  # Monado 的环境：数据源（copro-sim，经垫片）+ 帧时钟（按帧推进）+ 驱动的观察日志 + 帧号标记带的日志。
  # 这个文件由 compositor 测试包的 drop-in monado.service.d/20-psl-sim.conf 读（EnvironmentFile=-…）
  mkdir -p /run/psl-comptest-env
  cat > /run/psl-comptest-env/monado-sim.env <<E
LD_PRELOAD=$OPT/shim.so
COPRO_SIM_DIR=/run/copro-sim
PICO_COPRO_SYSFS=/run/copro-sim/sysfs/
PICO_SWAN_SOURCE=sim
PICO_SWAN_ENABLE=1
PICO_SWAN_SIM_CLOCK=frame
PICO_SWAN_IMU=1
PICO_SWAN_SIM_LOG_DIR=$run
PSL_FRAME_MARK=1
PSL_FRAME_MARK_ORIGIN=bl
E
  since=$(date '+%Y-%m-%d %H:%M:%S')
  last_mark() { journalctl --no-pager -o cat _SYSTEMD_USER_UNIT=monado.service --since "$since" | sed -n 's/.*PSL frame mark: frame \([0-9]*\) .*/\1/p' | tail -n1; }
  mark_reached() { local m; m=$(last_mark); [ -n "$m" ] && [ "$m" -ge "$1" ]; }
  args="--room $rec/room.json --out $run --render --eye-size $EYE_SIZE --shot-frames $SHOT_FRAMES"
  [ -z "$hold" ] || args="$args --hold-frames $hold --hold-dir $run/hold"
  # 运行时经 OpenXR loader 找（/etc/xdg/openxr/1/active_runtime.json），连 monado.socket 时 systemd 才启动 monado.service
  # shellcheck disable=SC2086
  as_psl $OPT/psl-room-app $args > "$log" 2>&1 &
  local pid=$!
  for f in ${hold//,/ }; do
    # 等应用停在这一帧上（或者应用已经退出）
    while kill -0 $pid 2>/dev/null && ! grep -q "holding frame $f\$" "$log"; do sleep 2; done
    kill -0 $pid 2>/dev/null || break
    # 应用交完这一帧就不再交了；等合成器在这之后又画了 3 帧，屏上一定是这一帧
    n0=$(last_mark); wait_until 1800 "marks-$name-f$f" mark_reached $(( ${n0:-0} + 3 ))
    echo "frame=$f mark_before=${n0:-0} mark_at_shot=$(last_mark)" >> "$RES/hold-$name.txt"
    shot "$name-f$f"
    # 再等 2 帧：合成器在应用不交帧的时候继续上屏，帧时钟不应当动（应用放行时自己核对）
    n0=$(last_mark); wait_until 1800 "marks-after-$name-f$f" mark_reached $(( ${n0:-0} + 2 ))
    echo "frame=$f mark_at_release=$(last_mark)" >> "$RES/hold-$name.txt"
    touch "$run/hold/release-$f"
  done
  wait $pid; say "app $name rc=$?"
  cp $RT/psl-compositor/monado.env "$RES/monado-env-$name.txt" 2>/dev/null
  uctl stop monado.service; wait_until 300 "monado-stopped-$name" monado_stopped
  journalctl --no-pager -o cat _SYSTEMD_USER_UNIT=monado.service --since "$since" > "$RES/monado-$name.log" 2>&1
  systemctl stop psl-copro-sim.service
  cp $WORK/copro-sim.transcript "$RES/copro-sim-$name.transcript" 2>/dev/null
  rm -rf "$run/hold"; mkdir -p "$RES/runs"; cp -R "$run" "$RES/runs/$name"
  say "collected $name $(ls "$run" | wc -l) files"
}

if session_ready; then
  replay run1 rec "$HOLD_FRAMES"
  replay run2 rec ""
  replay run-changed rec-changed ""
  # 反向用例（配置错了要报出来）：数据源照旧，但 Monado 没开帧时钟 → 应用找不到帧时钟，非零退出
  echo "COPRO_SIM_REPLAY=$WORK/rec/replay.bin" > $WORK/copro-sim.env; systemctl restart psl-copro-sim.service
  sed -i '/^PICO_SWAN_SIM_CLOCK=/d' /run/psl-comptest-env/monado-sim.env
  as_psl $OPT/psl-room-app --room $WORK/rec/room.json --out /tmp/noclock --render --eye-size "$EYE_SIZE" > "$RES/app-noclock.log" 2>&1
  say "app noclock rc=$?"
  uctl stop monado.service; wait_until 300 "monado-stopped-noclock" monado_stopped
  systemctl stop psl-copro-sim.service
fi
systemctl --failed --no-legend > "$RES/failed-units.txt" 2>&1
say "end $SC"
