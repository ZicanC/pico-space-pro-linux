#!/bin/bash
# psl-sdk 容器或 Builder VM 的 SDK 根里（psl 用户，没有 systemd）：外壳场景 container-shell。
# 一个人站着不动，只用看和捏，把外壳的操作走一遍：主页点图标开应用、点按和滚动送进应用、用条移动、拉角改大小、
# 手心按钮回主页、开第二个应用、最小化再从程序坞叫回来、控制中心、换到另一个平行空间再回来、把两个窗口组合起来一起移动再拆开、
# 锁上再捏出密码、转身重置视图、用条关掉、用屏幕键盘打一个中文词、打开环境、再拉一个角，直到窗口要一条大的交换链（8.4）。
# 头、眼、手来自一段录制（/rec/shell-tour，由 tests/shell/tour.py 的场景生成），按帧推进；录制在计划里的帧上停下来等应用和面板，
# 截屏，再往前走（tests/shell/run_tour.py，挂在 /ts）。然后杀掉 psl-shell 和 psl-spaced，看它们各自重新起来以后东西还在原处；
# 锁着的时候 psl-shell 没了，看窗口不会露出来。
# 判定见 tests/shell/shell_checks.py。会话的启动和 container-replay.sh 相同，差别是外壳模式：PSL_SPACED_SHELL=1，
# 由 psl-shell 画面板，不自动开应用。
# SCENARIO=around（container-around）：同样的会话，头显换成透视输出（链路帧 7104x3840），录制换成一个人走开 0.95 米（walk-away）。
# 环境张开多少、走远了露出房间，由 tests/shell/around.py 边操作边判定，最后一行是它的 RESULT。
set -u
RES=/res; REC=/rec/shell-tour; TIMEOUTS=0; SCENARIO=${SCENARIO:-tour}
export XDG_RUNTIME_DIR=/tmp/rt HOME=/tmp/home
# 父目录 /tmp 已经有了：-m 只作用于最深一层，正是这两个目录
# shellcheck disable=SC2174
mkdir -p -m700 $XDG_RUNTIME_DIR $HOME
export WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1 SWAYSOCK=$XDG_RUNTIME_DIR/sway-ipc.sock
export PSL_DESKTOP_APP_WAIT_S=60 PSL_DESKTOP_SPACED_WAIT_S=60 PSL_SPACED_SHELL=1
export PSL_SPACED_ENVIRONMENT=1   # 这里的 Vulkan 是 CPU 做的，不设就不画环境（6.6）
export PSL_SPACED_EVENTS=$XDG_RUNTIME_DIR/psl-desktop/events.jsonl PSL_TOUR_PROBE=/tmp/probe.jsonl PSL_SHELL_CONF=/ts/tour.conf
HMD=HEADLESS-1; SIM=/tmp/sim; HMD_MODE=3552x3840
[ "$SCENARIO" = around ] && { REC=/rec/walk-away; HMD_MODE=7104x3840; }
SHELL_BIN=$(command -v psl-shell || echo /usr/lib/psl-desktop/psl-shell)
say() { echo "[shell $(date -u +%H:%M:%S)] $*"; }
wait_until() {   # wait_until <秒> <说明> <命令…>
  local t=$1 what=$2 i=0; shift 2
  while ! "$@" >/dev/null 2>&1; do
    i=$((i+1)); [ $i -ge $((t*5)) ] && { say "timeout $what (${t}s)"; TIMEOUTS=$((TIMEOUTS+1)); return 1; }
    sleep 0.2
  done
}
visible() { psl-spacectl nodes | grep -q "\"id\":\"$1\",.*\"visible\":true"; }
absent() { ! psl-spacectl nodes | grep -q "\"id\":\"$1\","; }

start_spaced() {
  PSL_SPACED_SIM_CLOCK=1 PSL_SPACED_ROOM=$REC/room.json PSL_SPACED_FRAME_LOG=$RES/$1-frames.jsonl psl-spaced >> "$RES/spaced-$1.log" 2>&1 &
  wait_until 30 "spaced-socket-$1" psl-spacectl status
}
start_shell() { "$SHELL_BIN" >> "$RES/shell-$1.log" 2>&1 & }

mkdir -p $SIM $HOME/.local/share/applications $HOME/Documents $HOME/Downloads $HOME/Pictures
cat > $HOME/.local/share/applications/psl-probe.desktop <<'D'
[Desktop Entry]
Type=Application
Name=Probe
Icon=utilities-terminal
Exec=foot --title Probe -e python3 -B /ts/probe.py /tmp/probe.jsonl
D
cp $REC/manifest.json $RES/recording-manifest.json
[ "$SCENARIO" = around ] || cp $REC/plan.json $RES/plan.json

COPRO_SIM_REPLAY=$REC/replay.bin /usr/lib/psl-desktop-tests/copro-sim-replay $SIM /tmp/copro-sim.transcript 2>> $RES/copro-sim.err &
wait_until 10 "copro-sim" test -e $SIM/ready
cat > /tmp/sway.conf <<C
xwayland disable
swaybg_command -
default_border none
default_floating_border none
focus_follows_mouse no
focus_on_window_activation none
output $HMD mode $HMD_MODE position 0 0 scale 1
workspace xr output $HMD
assign [app_id="openxr"] workspace xr
for_window [app_id="openxr"] fullscreen enable
include /etc/psl/compositor/sway.d/*.conf
C
sway -c /tmp/sway.conf >> $RES/sway.log 2>&1 &
wait_until 20 "sway" test -S $SWAYSOCK
WAYLAND_DISPLAY=
for s in "$XDG_RUNTIME_DIR"/wayland-*; do [[ ${s##*/} =~ ^wayland-[0-9]*$ ]] && { WAYLAND_DISPLAY=${s##*/}; break; }; done
export WAYLAND_DISPLAY
# Monado：数据源是 copro-sim（经 LD_PRELOAD 垫片），驱动按帧推进（PICO_SWAN_SIM_CLOCK=frame）
{ echo PICO_SWAN_SOURCE=sim; echo PICO_SWAN_ENABLE=1; echo PICO_SWAN_SIM_CLOCK=frame
  echo COPRO_SIM_DIR=$SIM; echo PICO_COPRO_SYSFS=$SIM/sysfs/; echo LD_PRELOAD=/usr/lib/psl-copro-sim/shim.so
  echo PICO_SWAN_DISPLAY_MODE=bypass; echo PICO_SWAN_VIEW_ROT=none; [ "$SCENARIO" = around ] && echo PICO_SWAN_MR=1
  echo XRT_COMPOSITOR_SCALE_PERCENTAGE=100; echo XRT_COMPOSITOR_COMPUTE=0; echo XRT_COMPOSITOR_FORCE_WAYLAND=1; echo XRT_COMPOSITOR_XCB_FULLSCREEN=1
  echo PSL_XR_PATH_RESOLVED=window; echo PSL_FRAME_MARK=1; echo PSL_FRAME_MARK_ORIGIN=bl; } > $RES/monado-env.txt
# 上面刚生成的环境文件，静态检查时还不存在
# shellcheck source=/dev/null
( set -a; . $RES/monado-env.txt; set +a; sleep 1000000 | XRT_COMPOSITOR_LOG=info PICO_SWAN_LOG=info monado-service >> $RES/monado.log 2>&1 ) &
wait_until 20 "monado-socket" test -S $XDG_RUNTIME_DIR/monado_comp_ipc
wait_until 20 "simclock-socket" test -S $XDG_RUNTIME_DIR/pico_swan_simclock
start_spaced t1
export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus
dbus-daemon --session --address=$DBUS_SESSION_BUS_ADDRESS --nofork >> $RES/dbus.log 2>&1 &
wait_until 10 "dbus" test -S $XDG_RUNTIME_DIR/bus
/usr/lib/psl-desktop/psl-desktop-session start >> $RES/session.log 2>&1 || say "psl-desktop-session start 失败"
start_shell t1

# run_tour.py 和 around.py 每次截屏前运行这一行：等 psl-spaced 再交 2 帧、Monado 在那之后又合成 3 帧（每帧记一行标记），新的内容才一定在画面里
cat > /tmp/fresh.sh <<'F'
frames() { psl-spacectl status | sed -n 's/^OK .* frames=\([0-9]*\) .*/\1/p'; }
marks() { grep -c 'PSL frame mark: frame' /res/monado.log; }
f=$(frames); i=0; until [ "$(frames)" -ge $((f + 2)) ]; do i=$((i+1)); [ $i -lt 300 ] || exit 1; sleep 0.1; done
m=$(marks); i=0; until [ "$(marks)" -ge $((m + 3)) ]; do i=$((i+1)); [ $i -lt 300 ] || exit 1; sleep 0.1; done
F
end_session() {   # 停下来：窗口的虚拟显示器都收掉，各个进程自己退出
  /usr/lib/psl-desktop/psl-desktop-session stop >> $RES/session.log 2>&1
  swaymsg -t get_outputs -r > $RES/end-outputs.json
  pkill -x psl-shell; pkill -x foot; pkill -x thunar; pkill -x psl-spaced
  wait_until 20 "end" sh -c '! pgrep -x psl-shell && ! pgrep -x psl-spaced'
  pkill -x monado-service; pkill -f 'sleep 1000000'; pkill -x sway; pkill -x dbus-daemon; pkill -x copro-sim-repla  # 进程名只有 15 个字符
}

if [ "$SCENARIO" = around ]; then
  PYTHONPATH=/t REC_DIR=/rec PSL_SHELL=$SHELL_BIN timeout 600 python3 -B /ts/around.py $RES; rc=$?
  cp $PSL_SPACED_EVENTS $RES/t1-events.jsonl
  end_session
  exit $rc
fi

say "1. 走一遍（$(python3 -c 'import json; p=json.load(open("/rec/shell-tour/plan.json")); print(len(p["stops"]), "站")')）"
PSL_TOUR_SHOT=grim:$HMD PSL_TOUR_FRESH="sh /tmp/fresh.sh" python3 -B /ts/run_tour.py $REC/plan.json $RES t1- || TIMEOUTS=$((TIMEOUTS+1))
cp $PSL_SPACED_EVENTS $RES/t1-events.jsonl; cp $PSL_TOUR_PROBE $RES/t1-probe.jsonl
swaymsg -t get_outputs -r > $RES/t1-outputs.json; swaymsg -t get_tree -r > $RES/t1-tree.json
swaymsg -t get_binding_state -r > $RES/t1-mode.json
pgrep -ax thunar > $RES/t1-thunar.txt

say "2. 杀掉 psl-shell：窗口留着，面板没了；再起来以后面板回到原处"
app=$(pgrep -x foot | head -n1)   # 三次重启以后还应该是它
psl-spacectl shell "set window_size small"; sleep 2   # 不是默认的那一档：它们重新起来以后，窗口的大小也要对
psl-spacectl nodes > $RES/r-before-nodes.jsonl
pkill -KILL -x psl-shell; wait_until 20 "panels-gone" absent dock
psl-spacectl nodes > $RES/r-noshell-nodes.jsonl
start_shell t2; wait_until 30 "dock-back" visible dock; wait_until 30 "bar-back" visible bar:psl-probe
sleep 1; psl-spacectl nodes > $RES/r-shell-nodes.jsonl

say "3. 锁着的时候杀掉 psl-shell：窗口不露出来，再起来以后还锁着；去掉密码，锁就开了"
psl-spacectl shell lock; wait_until 20 "locked" visible pin   # 密码是走一遍的时候放好的
pkill -KILL -x psl-shell; wait_until 20 "pad-gone" absent pin
psl-spacectl nodes > $RES/r-dead-nodes.jsonl
start_shell t3; wait_until 30 "pad-back" visible pin
psl-spacectl nodes > $RES/r-pad-nodes.jsonl
psl-desktopctl passcode remove; wait_until 30 "open" visible bar:psl-probe
psl-spacectl nodes > $RES/r-open-nodes.jsonl
ls -A $HOME/.config/psl-desktop > $RES/r-files.txt

say "4. 杀掉 psl-spaced：应用不受影响；再起来以后窗口和面板回到原处"
pkill -KILL -x psl-spaced; wait_until 20 "spaced-killed" sh -c '! pgrep -x psl-spaced'
unset PSL_SPACED_EVENTS   # 不设就不写事件记录（8.6）
start_spaced t2; psl-spacectl status > $RES/r-status.txt
wait_until 60 "window-back" visible psl-probe; wait_until 30 "dock-back-2" visible dock; wait_until 30 "bar-back-2" visible bar:psl-probe
sleep 1; psl-spacectl nodes > $RES/r-spaced-nodes.jsonl
{ echo "app_before=$app"; echo "app_after=$(pgrep -x foot | head -n1)"; } > $RES/recover.txt

say "5. 停下来"
end_session
{ echo "input=recording"; echo "timeouts=$TIMEOUTS"; } > $RES/steps.txt
say "done, timeouts=$TIMEOUTS"
