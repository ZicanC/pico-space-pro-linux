#!/bin/bash
# 客体里（root，由 run.sh 转过来）：回放场景 desktop-replay。
# 头部位姿、注视、手、手柄来自一段录制（宿主用 simulator 的 psl-sim 生成，经 9p 共享目录的 rec/ 进来）：
# 能回放录制的 copro-sim（psl-desktop-tests 包）代替 psl-copro-sim.service，pico_swan 驱动按帧推进，
# psl-spaced 每出一帧发一次 step。步骤和 tests/in-container/container-replay.sh 相同，结果文件的名字也相同：
#   r1   回放 desk-drag，前后各截一次屏；启动器（菜单用 QEMU 的虚拟键盘按键）；多个窗口共用一个显示器；
#        虚拟键盘用命令按键
#   r1b  重启会话，看布局恢复
#   r2   同一段录制再回放一次          rc  回放改动过的轨迹
#   dpu  链路模式换成 DPU（compositor.conf 的 PROFILE=hmd-dpu），同一份布局
# 判定在宿主侧：checks.py 的 desktop-replay 场景。
set -u
SC=${1:-}
SHARE=/run/psl-comptest; RES=$SHARE/results; RT=/run/user/1000; CONF=/etc/psl/compositor.conf
LAYOUT=/home/psl/.local/state/psl-desktop/layout; FRAMES=/tmp/psl-desktop-frames.jsonl
EVENTS=$RT/psl-desktop/events.jsonl; REC=/tmp/rec
TIMEOUTS=0; KEYSEQ=0
READY_WAIT_S=$(sed -n 's/.*\bpsl\.deskwait=\([0-9]*\).*/\1/p' /proc/cmdline); READY_WAIT_S=${READY_WAIT_S:-2400}
mkdir -p "$RES"
say() { echo "PSL-COMPTEST $*"; }
uenv() { setpriv --reuid=1000 --regid=1000 --init-groups env HOME=/home/psl USER=psl XDG_RUNTIME_DIR=$RT DBUS_SESSION_BUS_ADDRESS=unix:path=$RT/bus "$@"; }
uctl() { uenv systemctl --user "$@"; }
wd() { uctl show-environment 2>/dev/null | sed -n 's/^WAYLAND_DISPLAY=//p'; }
as_psl() { uenv env SWAYSOCK=$RT/sway-ipc.sock WAYLAND_DISPLAY="$(wd)" PSL_DESKTOP_APP_WAIT_S=900 "$@"; }
ctl() { as_psl psl-spacectl "$@"; }
dctl() { as_psl psl-desktopctl "$@"; }
wait_until() {
  local t=$1 what=$2 i=0; shift 2
  while ! "$@" >/dev/null 2>&1; do
    i=$((i+1)); [ $i -ge "$t" ] && { say "timeout $what (${t}s)"; TIMEOUTS=$((TIMEOUTS+1)); return 1; }
    sleep 1
  done
  say "reached $what (${i}s)"
}
session_ready() { [ "$(uctl is-active psl-session.target)" = active ] && grep -q '^PSL_HMD_IS_OUTPUT=' $RT/psl-compositor/state.env; }
set_conf() { sed -i "s|^$1=.*|$1=$2|" $CONF; grep -q "^$1=$2\$" $CONF || { say "timeout set_conf-$1"; TIMEOUTS=$((TIMEOUTS+1)); }; }
# sim_replay <录制名> <标签>：起一个回放这段录制的 copro-sim（放在 psl-copro-sim.service 的位置上），并给 Monado 写好环境
sim_replay() {
  systemctl stop psl-copro-sim.service psl-desktop-replay-sim.service 2>/dev/null
  systemctl reset-failed psl-desktop-replay-sim.service 2>/dev/null
  systemd-run --quiet --unit=psl-desktop-replay-sim --uid=psl --gid=psl -p RuntimeDirectory=copro-sim -p RuntimeDirectoryMode=0755 \
    -E COPRO_SIM_REPLAY=$REC/$1/replay.bin /usr/lib/psl-desktop-tests/copro-sim-replay /run/copro-sim /tmp/copro-sim-$2.transcript
  wait_until 60 "copro-sim-$2" test -e /run/copro-sim/ready
  mkdir -p /run/psl-comptest-env
  cat > /run/psl-comptest-env/monado-sim.env <<'E'
LD_PRELOAD=/usr/lib/psl-copro-sim/shim.so
COPRO_SIM_DIR=/run/copro-sim
PICO_COPRO_SYSFS=/run/copro-sim/sysfs/
PICO_SWAN_SOURCE=sim
PICO_SWAN_ENABLE=1
PICO_SWAN_SIM_CLOCK=frame
PICO_SWAN_LOG=info
PSL_FRAME_MARK=1
PSL_FRAME_MARK_ORIGIN=bl
E
}
MONADO_SINCE=$(date '+%Y-%m-%d %H:%M:%S')
last_mark() { journalctl --no-pager -o cat _SYSTEMD_USER_UNIT=monado.service --since "$MONADO_SINCE" | sed -n 's/.*PSL frame mark: frame \([0-9]*\) .*/\1/p' | tail -n1; }
mark_reached() { local m; m=$(last_mark); [ -n "$m" ] && [ "$m" -ge "$1" ]; }
mono() { ctl status | sed -n 's/^clock mono_ns=\([0-9]*\)$/\1/p' | awk '{printf "%.3f", $1 / 1e9}'; }
frames() { ctl status | sed -n 's/^OK .* frames=\([0-9]*\) .*/\1/p'; }
windows_ready() {
  local l; l=$(ctl list) || return 1
  [ "$(echo "$l" | grep -c '^window .* output=HEADLESS-[0-9]* .* uploads=[1-9]')" = "${1:-3}" ]
}
win_shown() { ctl list | grep -q "^window id=$1 .* output=HEADLESS-[0-9]* .* uploads=[1-9]"; }
win_gone() { ctl list | grep -q "^window id=$1 .* output=- "; }
kbd_shown() { ctl list | grep -q '^window id=keyboard .* uploads=[1-9]'; }
# 窗口树里有 app_id 以这个开头的应用窗口（虚拟输出一建好就能抓到黑的一帧，只看“抓到并上传过”不够）
app_shown() { as_psl swaymsg -t get_tree -r | grep -q "\"app_id\": *\"$1"; }
captures() { ctl list | sed -n 's/.* captures=\([0-9]*\) .*/\1/p' | paste -sd, -; }
uploads_done() { ! ctl list | grep '^window .* output=HEADLESS' | awk '{c=""; u=""; for (i=1;i<=NF;i++) { if ($i ~ /^captures=/) c=substr($i,10); if ($i ~ /^uploads=/) u=substr($i,9) } if (c != u) print}' | grep -q .; }
settle() {
  local last="" same=0 i=0 cur
  while [ $same -lt 4 ] && [ $i -lt 100 ]; do
    cur=$(captures); if [ "$cur" = "$last" ] && uploads_done; then same=$((same+1)); else same=0; last=$cur; fi
    i=$((i+1)); sleep 3
  done
  [ $same -ge 4 ] || { say "timeout settle"; TIMEOUTS=$((TIMEOUTS+1)); }
}
frames_advanced() { local f; f=$(frames); [ -n "$f" ] && [ "$f" -ge "$1" ]; }
# shot <名字>：同 run.sh，另外把 psl-spaced 自己画的面板（虚拟键盘）交出去的那份像素也存成参考图
shot() {
  local name=$1 id out f0 m0 mb ma
  settle
  ctl list > "$RES/$name-list.txt"
  as_psl swaymsg -t get_tree -r > "$RES/$name-tree.json" 2>/dev/null
  sed -n 's/^window id=\([^ ]*\) .* output=\(HEADLESS-[0-9]*\) .*/\1 \2/p' "$RES/$name-list.txt" | while read -r id out; do
    as_psl grim -o "$out" -t ppm "/tmp/ref-$id.ppm" 2>>"$RES/grim.err"
    cp "/tmp/ref-$id.ppm" "$RES/$name-ref-$id.ppm" 2>>"$RES/grim.err"; rm -f "/tmp/ref-$id.ppm"
  done
  grep ' builtin' "$RES/$name-list.txt" | grep -v ' hidden' | sed -n 's/^window id=\([^ ]*\) .*/\1/p' | while read -r id; do
    ctl dump "$id" "/tmp/ref-$id.ppm" >> "$RES/dump.log" 2>&1
    cp "/tmp/ref-$id.ppm" "$RES/$name-ref-$id.ppm" 2>>"$RES/grim.err"; rm -f "/tmp/ref-$id.ppm"
  done
  f0=$(frames); wait_until 600 "frames-$name" frames_advanced $(( ${f0:-0} + 2 ))
  m0=$(last_mark); wait_until 900 "marks-$name" mark_reached $(( ${m0:-0} + 3 ))
  rm -f "$RES/ack-$name"
  mb=$(mono); say "shot $name"; wait_until 300 "ack-$name" test -e "$RES/ack-$name"; ma=$(mono)
  printf 'mono_before=%s\nmono_after=%s\nhow=qemu\n' "$mb" "$ma" > "$RES/$name.meta"
  ctl simclock status > "$RES/$name-clock.txt"
}
key() { KEYSEQ=$((KEYSEQ+1)); rm -f "$RES/ack-key-$KEYSEQ"; say "key $KEYSEQ $*"; wait_until 120 "ack-key-$KEYSEQ" test -e "$RES/ack-key-$KEYSEQ"; }
no_proc() { ! pgrep -x "$1"; }
apps_started() { [ "$(uctl is-active psl-desktop-apps.service)" = active ]; }
replay_ended() { ctl simclock status | grep -q ' ended=1 '; }
keys_done() { ctl simclock status | grep -q ' keys_waiting=0 '; }
typed_lines() { [ "$(wc -l < /tmp/typed.txt)" = "$1" ]; }
# start_session <录制名> <标签>：（重新）起回放用的 copro-sim 和图形会话，等三个窗口就绪
start_session() {
  local pids
  pids="$(pgrep -x sway | head -n1) $(pgrep -x psl-spaced | head -n1) $(pgrep -x monado-service | head -n1) $(pgrep -x foot; pgrep -x netsurf-gtk3; pgrep -x thunar)"
  systemctl stop psl-compositor.service
  OLD_PIDS=$pids; wait_until 300 "old-session-gone-$2" old_gone
  rm -f $RT/psl-compositor/state.env /tmp/typed.txt $FRAMES      # 帧日志由 psl-spaced 自己重新建（root 建的它写不进去）
  sim_replay "$1" "$2"
  sleep 1; MONADO_SINCE=$(date '+%Y-%m-%d %H:%M:%S')
  systemctl start psl-compositor.service
  wait_until 300 "session-$2" session_ready
  wait_until 900 "spaced-control-$2" ctl status
  wait_until "$READY_WAIT_S" "apps-started-$2" apps_started
  wait_until "$READY_WAIT_S" "windows-ready-$2" windows_ready
  cat $RT/psl-compositor/monado.env /run/psl-comptest-env/monado-sim.env > "$RES/monado-env-$2.txt" 2>/dev/null
}
old_gone() { local p; for p in $OLD_PIDS; do kill -0 "$p" 2>/dev/null && return 1; done; return 0; }
# replay <录制名> <标签> <截屏 1/0>：会话已经就绪（默认布局）。摆好回放前的布局，回放，把结果收齐
replay() {
  local tag=$2 shots=$3
  { dctl snap browser wall.front 0 0.5; dctl pin browser 1; dctl vkbd show; dctl focus terminal; } > "$RES/$tag-pre.txt" 2>&1
  wait_until 300 "keyboard-shown-$tag" kbd_shown
  ctl status > "$RES/$tag-status.txt"
  ctl planes > "$RES/$tag-planes.txt"
  [ "$shots" = 1 ] && shot "$tag-before"
  ctl list > "$RES/$tag-before-list.txt"
  ctl simclock start > "$RES/$tag-start.txt" 2>&1
  wait_until 1800 "replay-ended-$tag" replay_ended
  wait_until 120 "keys-typed-$tag" keys_done
  wait_until 60 "typed-file-$tag" test -s /tmp/typed.txt
  ctl simclock status > "$RES/$tag-clock.txt"
  ctl list > "$RES/$tag-after-list.txt"
  cp $EVENTS "$RES/$tag-events.jsonl"
  cp $LAYOUT "$RES/$tag-layout"
  cp /tmp/typed.txt "$RES/$tag-typed.txt" 2>/dev/null
  [ "$shots" = 1 ] && shot "$tag-after"
  say "replay-done $tag $(cat "$RES/$tag-clock.txt")"
}
collect() {
  journalctl --no-pager -b -o short-monotonic > "$RES/journal.txt" 2>&1
  journalctl --no-pager -b -o cat _SYSTEMD_USER_UNIT=monado.service > "$RES/monado.log" 2>&1
  journalctl --no-pager -b -o cat _SYSTEMD_USER_UNIT=psl-desktop.service > "$RES/spaced.log" 2>&1
  journalctl --no-pager -b -o cat _SYSTEMD_USER_UNIT=psl-desktop-apps.service > "$RES/session.log" 2>&1
  journalctl --no-pager -b -o cat -u psl-desktop-replay-sim > "$RES/copro-sim.log" 2>&1
  uctl --failed --no-legend > "$RES/failed-user-units.txt" 2>&1
  systemctl --failed --no-legend > "$RES/failed-units.txt" 2>&1
  cat /proc/cmdline > "$RES/cmdline.txt"; uname -r > "$RES/kernel.txt"
  pacman --dbpath /usr/lib/psl/pacman -Q monado-pico psl-compositor psl-desktop psl-desktop-tests psl-copro-sim netsurf thunar foot sway > "$RES/versions.txt" 2>&1
  { echo "input=qmp-keyboard"; echo "timeouts=$TIMEOUTS"; } > "$RES/steps.txt"
}

say "begin $SC kernel=$(uname -r)"
wait_until 240 "boot-session" session_ready || { collect; say "end-early $SC"; exit 1; }
# 录制从共享目录拷到本地（psl 用户要读）
if ! cp -r $SHARE/rec $REC || [ ! -f $REC/desk-drag/replay.bin ]; then say "timeout no-recording"; TIMEOUTS=$((TIMEOUTS+1)); collect; say "end-early $SC"; exit 1; fi
chmod -R a+rX $REC
cp $REC/desk-drag/manifest.json "$RES/recording-manifest.json"; cp $REC/desk-drag-changed/manifest.json "$RES/recording-changed-manifest.json"
uenv mkdir -p /home/psl/Documents /home/psl/Downloads /home/psl/Pictures
# 这个场景里的终端跑一个 cat：打进来的每一行写进 /tmp/typed.txt（检查虚拟键盘用）
cat > /tmp/apps-replay.conf <<'C'
browser|netsurf-gtk3|1280x800|netsurf-gtk3 file:///usr/share/psl/desktop/start/index.html
terminal|psl-terminal|1024x768|foot --app-id psl-terminal -e sh -c 'echo psl-desktop test: typed lines go to /tmp/typed.txt; exec cat > /tmp/typed.txt'
files|thunar|1024x768|thunar
C
uctl set-environment PSL_SPACED_FRAME_LOG=$FRAMES PSL_DESKTOP_APP_WAIT_S=900 PSL_DESKTOP_SPACED_WAIT_S=900 PSL_DESKTOP_APPS=/tmp/apps-replay.conf \
  PSL_SPACED_SIM_CLOCK=1 PSL_SPACED_INPUT=gaze,hands,controllers PSL_SPACED_ROOM=$REC/desk-drag/room.json PSL_SPACED_EVENTS=$EVENTS
uctl enable psl-desktop.target; say "enable rc=$?"

say "step 1 replay desk-drag (r1)"
start_session desk-drag r1
replay desk-drag r1 1

say "step 2 launcher"
dctl launch terminal > "$RES/launch-1.txt" 2>&1
wait_until 900 "terminal-2" win_shown terminal-2
ctl list > "$RES/launch-1-list.txt"
{ dctl move terminal-2 -0.73 2.01 -0.77; dctl face terminal-2; } >> "$RES/launch-1.txt" 2>&1
key meta_l+spc                       # Super+空格：sway 的绑定 → psl-desktopctl launcher
wait_until 900 "launcher-shown" win_shown launcher
wait_until 900 "launcher-app" app_shown psl-launcher
ctl list > "$RES/launcher-list.txt"
as_psl swaymsg -t get_tree -r > "$RES/launcher-tree.json" 2>/dev/null
echo "OK launcher (Super+space)" > "$RES/launch-2.txt"
sleep 5; key 3                       # 菜单的第 3 项（calendar）。键盘焦点在启动器的窗口上
wait_until 900 "calendar-2" win_shown calendar-2
wait_until 900 "calendar-2-app" app_shown psl-calendar-2-
wait_until 300 "launcher-closed" win_gone launcher
shot launch
cp $LAYOUT "$RES/launch-layout"

say "step 3 shared display"
dctl launch calendar --on terminal-2 > "$RES/shared.txt" 2>&1
shot shared

say "step 4 virtual keyboard by command"
dctl focus terminal
for k in o k '>'; do dctl vkbd key "$k" >> "$RES/vkbd.txt" 2>&1; done
wait_until 120 "keys-typed-cmd" keys_done
wait_until 60 "typed-file-cmd" typed_lines 2
cp /tmp/typed.txt "$RES/typed-cmd.txt" 2>/dev/null
dctl vkbd hide >> "$RES/vkbd.txt" 2>&1
ctl list > "$RES/vkbd-hidden-list.txt"
cp $FRAMES "$RES/r1-frames.jsonl"

say "step 5 restart"
cp $LAYOUT "$RES/layout-before-restart"
start_session desk-drag r1b
ctl status > "$RES/restored-status.txt"
ctl list > "$RES/restored-list.txt"
cp $LAYOUT "$RES/layout-after-restart"
shot restored

say "step 6 replay again (r2)"
uctl stop psl-desktop.target; wait_until 300 "desktop-stopped-r2" no_proc psl-spaced
rm -f $LAYOUT
start_session desk-drag r2
replay desk-drag r2 0

say "step 7 replay the changed trajectory (rc)"
uctl stop psl-desktop.target; wait_until 300 "desktop-stopped-rc" no_proc psl-spaced
rm -f $LAYOUT
start_session desk-drag-changed rc
replay desk-drag-changed rc 0

say "step 8 dpu link mode"
set_conf PROFILE hmd-dpu
start_session desk-drag dpu
ctl status > "$RES/dpu-status.txt"
shot dpu
cp $FRAMES "$RES/dpu-frames.jsonl"
as_psl swaymsg -t get_outputs -r > "$RES/outputs-dpu.json" 2>/dev/null

cp "$RES/monado-env-r1.txt" "$RES/monado-env.txt" 2>/dev/null
collect
say "end $SC"
