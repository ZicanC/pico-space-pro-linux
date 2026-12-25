#!/bin/bash
# 客体里（root，由 run.sh 转过来）：回放场景 desktop-replay（窗口上屏）和 desktop-replay-lease（DRM 租约，步骤相同）；
# MR 桌面 desktop-mr、desktop-mr-lease（见 mr_steps）。
# 头部位姿、注视、手、手柄来自一段录制（宿主用 simulator 的 psl-sim 生成，经 9p 共享目录的 rec/ 进来）：
# 能回放录制的 copro-sim（psl-desktop-tests 包）代替 psl-copro-sim.service，pico_swan 驱动按帧推进，
# psl-spaced 每出一帧发一次 step。步骤和 tests/in-container/container-replay.sh 相同，结果文件的名字也相同：
#   r1   回放 desk-drag，前后各截一次屏；启动器（菜单用 QEMU 的虚拟键盘按键）；多个窗口共用一个显示器；
#        虚拟键盘用命令按键；设置（菜单用 QEMU 的虚拟键盘按键）；通知
#   r1b  重启会话，看布局和设置恢复
#   r2   同一段录制再回放一次，中途停在第 95 帧和第 221 帧各截一次屏          rc  回放改动过的轨迹
#   dpu  链路模式换成 DPU（compositor.conf 的 PROFILE=hmd-dpu），同一份布局；然后杀掉 psl-spaced，看它被重新拉起之后
#        窗口是不是接回来了、三个应用是不是没有跟着重启
# 判定在宿主侧：checks.py 的 desktop-replay 场景。
set -u
SC=${1:-}
SHARE=/run/psl-comptest; RES=$SHARE/results; RT=/run/user/1000; CONF=/etc/psl/compositor.conf
LAYOUT=/home/psl/.local/state/psl-desktop/layout; FRAMES=/tmp/psl-desktop-frames.jsonl
EVENTS=$RT/psl-desktop/events.jsonl; REC=/tmp/rec
TIMEOUTS=0; KEYSEQ=0
READY_WAIT_S=$(sed -n 's/.*\bpsl\.deskwait=\([0-9]*\).*/\1/p' /proc/cmdline); READY_WAIT_S=${READY_WAIT_S:-2400}
# 慢的路径：DRM 租约（每帧多一次整帧读回）和 MR（链路帧双倍宽）。软件渲染下 Monado 一帧要几十秒到一分多钟，
# 运行中创建交换链时 Monado 默认只等 10 秒：给 monado-service 放宽（compositor/README.md §3.10）。等合成器出帧的上限也放长
SLOW=0; MARK_WAIT=900
case "$SC" in *-lease|desktop-mr*) SLOW=1; MARK_WAIT=2400 ;; esac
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
  [ "$SLOW" = 0 ] || echo "PSL_VK_CMD_WAIT_ATTEMPTS=1800" >> /run/psl-comptest-env/monado-sim.env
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
  m0=$(last_mark); wait_until "$MARK_WAIT" "marks-$name" mark_reached $(( ${m0:-0} + 3 ))
  rm -f "$RES/ack-$name"
  mb=$(mono); say "shot $name"; wait_until 300 "ack-$name" test -e "$RES/ack-$name"; ma=$(mono)
  printf 'mono_before=%s\nmono_after=%s\nhow=qemu\n' "$mb" "$ma" > "$RES/$name.meta"
  ctl simclock status > "$RES/$name-clock.txt"
}
key() { KEYSEQ=$((KEYSEQ+1)); rm -f "$RES/ack-key-$KEYSEQ"; say "key $KEYSEQ $*"; wait_until 120 "ack-key-$KEYSEQ" test -e "$RES/ack-key-$KEYSEQ"; }
no_proc() { ! pgrep -x "$1"; }
apps_started() { [ "$(uctl is-active psl-desktop-apps.service)" = active ]; }
replay_ended() { ctl simclock status | grep -q ' ended=1 '; }
held_at() { ctl simclock status | grep -q " held=$1 "; }
setting_is() { [ "$(dctl settings get "$1")" = "$2" ]; }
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
# replay <录制名> <标签> <截屏 1/0> [<要停住的帧…>]：会话已经就绪（默认布局）。摆好回放前的布局，回放，把结果收齐。
# 给了要停住的帧时：回放走到那一帧就停下（psl-spaced 不再推进录制、不再读输入，画面照常提交），截一次屏，再放行
replay() {
  local tag=$2 shots=$3 holds=${4:-} h
  { dctl snap browser wall.front 0 0.5; dctl pin browser 1; dctl vkbd show; dctl focus terminal; } > "$RES/$tag-pre.txt" 2>&1
  wait_until 300 "keyboard-shown-$tag" kbd_shown
  ctl status > "$RES/$tag-status.txt"
  ctl planes > "$RES/$tag-planes.txt"
  [ "$shots" = 1 ] && shot "$tag-before"
  ctl list > "$RES/$tag-before-list.txt"
  [ -z "$holds" ] || ctl simclock hold "${holds// /,}" > "$RES/$tag-hold.txt" 2>&1
  ctl simclock start > "$RES/$tag-start.txt" 2>&1
  for h in $holds; do
    wait_until 1800 "held-$tag-$h" held_at "$h"
    shot "$tag-hold-$h"
    ctl simclock release >> "$RES/$tag-hold.txt" 2>&1
  done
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
  pacman --dbpath /usr/lib/psl/pacman -Q monado-pico psl-compositor psl-desktop psl-desktop-tests psl-copro-sim netsurf thunar foot sway mako libnotify > "$RES/versions.txt" 2>&1
  { echo "input=qmp-keyboard"; echo "timeouts=$TIMEOUTS"; } > "$RES/steps.txt"
}

say "begin $SC kernel=$(uname -r)"
wait_until 240 "boot-session" session_ready || { collect; say "end-early $SC"; exit 1; }
# 录制从共享目录拷到本地（psl 用户要读）
if ! cp -R $SHARE/rec $REC || [ ! -f $REC/desk-drag/replay.bin ]; then say "timeout no-recording"; TIMEOUTS=$((TIMEOUTS+1)); collect; say "end-early $SC"; exit 1; fi
chmod -R a+rX $REC
cp $REC/desk-drag/manifest.json "$RES/recording-manifest.json"; cp $REC/desk-drag-changed/manifest.json "$RES/recording-changed-manifest.json"
uenv mkdir -p /home/psl/Documents /home/psl/Downloads /home/psl/Pictures
# 这个场景里的终端跑一个 cat：打进来的每一行写进 /tmp/typed.txt（检查虚拟键盘用）
cat > /tmp/apps-replay.conf <<'C'
browser|netsurf-gtk3|1280x800|netsurf-gtk3 file:///usr/share/psl/desktop/start/blocks.html
terminal|psl-terminal|1024x768|foot --app-id psl-terminal -e sh -c 'echo psl-desktop test: typed lines go to /tmp/typed.txt; exec cat > /tmp/typed.txt'
files|thunar|1024x768|thunar
C
uctl set-environment PSL_SPACED_FRAME_LOG=$FRAMES PSL_DESKTOP_APP_WAIT_S=900 PSL_DESKTOP_SPACED_WAIT_S=900 \
  PSL_SPACED_SIM_CLOCK=1 PSL_SPACED_INPUT=gaze,hands,controllers PSL_SPACED_ROOM=$REC/desk-drag/room.json PSL_SPACED_EVENTS=$EVENTS
uctl enable psl-desktop.target; say "enable rc=$?"

# MR 桌面：PROFILE=hmd-bypass-mr（链路帧 7104x3840，左半是乘过 Alpha 的画面，右半是 Alpha 图）。psl-spaced 不指定混合模式：
# 运行时首选 Alpha 混合它就用 Alpha 混合。头停在录制的第 1 帧（不开始回放）。应用是默认的三个。
#   mr         三个窗口加虚拟键盘的面板，默认布局
#   mr-moved   用命令把终端右移 20 厘米、文件管理器缩到 0.8 倍之后
mr_steps() {
  set_conf PROFILE hmd-bypass-mr
  say "step 1 mr desktop"
  start_session desk-drag mr
  dctl vkbd show > "$RES/mr-pre.txt" 2>&1
  wait_until 900 "keyboard-shown-mr" kbd_shown
  ctl status > "$RES/mr-status.txt"
  shot mr
  say "step 2 move and scale"
  { dctl slide terminal 0.20 0 0; dctl scale files 0.8; } > "$RES/mr-ops.txt" 2>&1
  shot mr-moved
  cp $FRAMES "$RES/mr-frames.jsonl"
  journalctl --no-pager -o cat _SYSTEMD_USER_UNIT=psl-desktop.service --since "$MONADO_SINCE" > "$RES/spaced-mr.log" 2>&1
  as_psl swaymsg -t get_outputs -r > "$RES/outputs-mr.json" 2>/dev/null
  cp "$RES/monado-env-mr.txt" "$RES/monado-env.txt" 2>/dev/null
  collect
  say "end $SC"
}
case "$SC" in desktop-mr*) mr_steps; exit 0 ;; esac

uctl set-environment PSL_DESKTOP_APPS=/tmp/apps-replay.conf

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

say "step 4b settings"
{ echo "default=$(dctl settings get launch.distance) $(dctl settings get launch.width)"
  echo "set-distance=$(dctl settings set launch.distance 0.9 2>&1)"
  echo "set-width=$(dctl settings set launch.width 0.4 2>&1)"
  echo "set-bad=$(dctl settings set launch.distance 99 2>&1)"
  echo "set-unknown=$(dctl settings set window.colour red 2>&1)"
  echo "add=$(dctl settings launcher add note 640x400 0.5 "foot --app-id %APPID% -e sh -c 'echo psl settings test; exec sleep infinity'" 2>&1)"
} > "$RES/settings.txt"
dctl settings list > "$RES/settings-list.txt" 2>&1
dctl launch note > "$RES/settings-launch.txt" 2>&1
wait_until 900 "note-2" win_shown note-2
wait_until 900 "note-2-app" app_shown psl-note-2-
ctl list > "$RES/settings-launch-list.txt"
{ dctl move note-2 0.45 0.95 -0.45; dctl face note-2; } >> "$RES/settings-launch.txt" 2>&1
key meta_l+comma                     # Super+逗号：sway 的绑定 → psl-desktopctl settings menu
wait_until 900 "settings-shown" win_shown settings
wait_until 900 "settings-app" app_shown psl-settings
ctl list > "$RES/settings-menu-list.txt"
as_psl swaymsg -t get_tree -r > "$RES/settings-menu-tree.json" 2>/dev/null
echo "OK settings menu (Super+comma)" > "$RES/settings-menu.txt"
sleep 5; key 1                       # 菜单的第 1 项换到下一档：0.90 → 1.20。键盘焦点在设置的窗口上
wait_until 300 "settings-menu-changed" setting_is launch.distance 1.20
key q
wait_until 300 "settings-closed" win_gone settings
dctl settings list > "$RES/settings-list-after-menu.txt" 2>&1
cp /home/psl/.config/psl-desktop/settings "$RES/settings-file" 2>/dev/null
cp /home/psl/.config/psl-desktop/launcher.conf "$RES/settings-launcher-file" 2>/dev/null

say "step 4c notification"
ctl list > "$RES/notify-before-list.txt"
{ as_psl notify-send -a psl-test -t 600000 "PSL desktop" "notification check"; echo "rc=$?"; } > "$RES/notify-send.txt" 2>&1
wait_until 900 "notification-shown" win_shown notifications
as_psl busctl --user call org.freedesktop.Notifications /fr/emersion/Mako fr.emersion.Mako ListNotifications > "$RES/notify-daemon.txt" 2>&1
shot extras
as_psl makoctl dismiss -a > "$RES/notify-dismiss.txt" 2>&1
wait_until 300 "notification-gone" win_gone notifications
ctl list > "$RES/notify-after-list.txt"
cp $LAYOUT "$RES/extras-layout"
cp $FRAMES "$RES/r1-frames.jsonl"
journalctl --no-pager -o cat _SYSTEMD_USER_UNIT=psl-desktop.service --since "$MONADO_SINCE" > "$RES/spaced-r1.log" 2>&1
journalctl --no-pager -o cat _SYSTEMD_USER_UNIT=monado.service --since "$MONADO_SINCE" > "$RES/monado-r1.log" 2>&1

say "step 5 restart"
cp $LAYOUT "$RES/layout-before-restart"
start_session desk-drag r1b
ctl status > "$RES/restored-status.txt"
ctl list > "$RES/restored-list.txt"
cp $LAYOUT "$RES/layout-after-restart"
dctl settings list > "$RES/settings-list-restored.txt" 2>&1
shot restored

say "step 6 replay again (r2)"
uctl stop psl-desktop.target; wait_until 300 "desktop-stopped-r2" no_proc psl-spaced
rm -f $LAYOUT
start_session desk-drag r2
replay desk-drag r2 0 "95 221"
cp $FRAMES "$RES/r2-frames.jsonl"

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
as_psl swaymsg -t get_outputs -r > "$RES/outputs-dpu.json" 2>/dev/null

say "step 8b psl-spaced killed and restarted"
# psl-spaced 出错退出（这里用 SIGKILL 代替：比如运行时那边创建交换链超时，它就是这样不做清理地退出的）之后，
# systemd 按 Restart=on-failure 把它重新拉起。它要按运行时目录里的记录把窗口接回来；三个应用和 Monado 不应该跟着重启
app_pids() { for n in netsurf-gtk3 foot thunar; do pgrep -x "$n" | head -n1; done | paste -sd, -; }
restarts() { uctl show -p NRestarts --value psl-desktop.service; }
sp0=$(pgrep -x psl-spaced | head -n1); mo0=$(pgrep -x monado-service | head -n1); ap0=$(app_pids); nr0=$(restarts)
spaced_changed() { local p; p=$(pgrep -x psl-spaced | head -n1); [ -n "$p" ] && [ "$p" != "$sp0" ]; }
ctl list > "$RES/recover-before-list.txt"
kill -KILL "$sp0"
wait_until 300 "spaced-restarted" spaced_changed
wait_until 900 "spaced-control-recovered" ctl status
wait_until "$READY_WAIT_S" "windows-ready-recovered" windows_ready
ctl status > "$RES/recover-status.txt"
{ echo "spaced_pid_before=$sp0"; echo "spaced_pid_after=$(pgrep -x psl-spaced | head -n1)"
  echo "monado_pid_before=$mo0"; echo "monado_pid_after=$(pgrep -x monado-service | head -n1)"
  echo "apps_before=$ap0"; echo "apps_after=$(app_pids)"
  echo "restarts_before=$nr0"; echo "restarts_after=$(restarts)"; } > "$RES/recover.txt"
shot dpu-recovered
cp $FRAMES "$RES/dpu-frames.jsonl"

# 只在租约场景里，而且只是观察（不计入超时、不进通过与否）：Monado 的等待不放宽（默认 10 秒）时，运行中新开一个窗口会怎样。
# 记下：启动命令的结果、psl-spaced 和 Monado 的进程号前后、psl-desktop.service 重启了几次、三个应用的进程号前后、之后的窗口表
if [ "$SC" = desktop-replay-lease ]; then
  say "step 9 default wait (observation only)"
  obs_wait() { local t=$1 what=$2 i=0; shift 2; while ! "$@" >/dev/null 2>&1; do i=$((i+1)); [ $i -ge "$t" ] && { say "observe $what not-reached (${t}s)"; return 1; }; sleep 1; done; say "observe $what reached (${i}s)"; }
  set_conf PROFILE hmd-bypass
  SLOW=0; T0=$TIMEOUTS
  start_session desk-drag dw
  sp0=$(pgrep -x psl-spaced | head -n1); mo0=$(pgrep -x monado-service | head -n1); ap0=$(app_pids); nr0=$(restarts)
  DW_SINCE=$(date '+%Y-%m-%d %H:%M:%S')
  { as_psl psl-desktopctl launch terminal; echo "rc=$?"; } > "$RES/dw-launch.txt" 2>&1
  # 创建有没有超时取决于它正好撞上合成器一帧的哪一段：成功了就没有后面的事；失败了 psl-spaced 会退出，等它回来
  three_shown() { [ "$(ctl list | grep -c '^window .* output=HEADLESS-[0-9]* .* uploads=[1-9]')" -ge 3 ]; }
  if grep -q '^rc=0' "$RES/dw-launch.txt"; then
    say "observe dw-launch succeeded within the default wait"
  else
    obs_wait 600 "dw-spaced-restarted" spaced_changed
    obs_wait 600 "dw-control-back" ctl status
    obs_wait 600 "dw-windows-back" three_shown
  fi
  sleep 30
  as_psl swaymsg -t get_tree -r > "$RES/dw-tree.json" 2>/dev/null
  ctl list > "$RES/dw-list.txt" 2>&1
  { echo "session_timeouts=$((TIMEOUTS - T0))"
    echo "spaced_pid_before=$sp0"; echo "spaced_pid_after=$(pgrep -x psl-spaced | head -n1)"
    echo "monado_pid_before=$mo0"; echo "monado_pid_after=$(pgrep -x monado-service | head -n1)"
    echo "apps_before=$ap0"; echo "apps_after=$(app_pids)"
    echo "restarts_before=$nr0"; echo "restarts_after=$(restarts)"
    echo "monado_timeouts=$(journalctl --no-pager -o cat _SYSTEMD_USER_UNIT=monado.service --since "$DW_SINCE" | grep -c 'VK_TIMEOUT')"
    echo "spaced_create_failed=$(journalctl --no-pager -o cat _SYSTEMD_USER_UNIT=psl-desktop.service --since "$DW_SINCE" | grep -c 'xrCreateSwapchain failed')"
    echo "env_has_wait=$(grep -c PSL_VK_CMD_WAIT_ATTEMPTS /run/psl-comptest-env/monado-sim.env)"
  } > "$RES/dw.txt" 2>&1
  TIMEOUTS=$T0
fi

cp "$RES/monado-env-r1.txt" "$RES/monado-env.txt" 2>/dev/null
collect
say "end $SC"
