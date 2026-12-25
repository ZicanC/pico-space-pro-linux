#!/bin/bash
# psl-sdk 容器里（psl 用户，没有 systemd）：回放场景。头部位姿、注视、手、手柄都来自一段录制（/rec/<名字>），
# 由能回放录制的 copro-sim 喂给 pico_swan 驱动；驱动按帧推进，psl-spaced 每出一帧发一次 step。
# 判定见 checks.py 的 container-replay 场景。步骤：
#   r1   回放 desk-drag：回放前后各截一次屏；然后试启动器、多个窗口共用一个显示器、设置、通知；再重启一次看布局和设置恢复
#   r2   同一段录制再回放一次（事件流要和 r1 逐行相同）。这一次让回放停在第 95 帧（右手正拖着终端）和第 221 帧
#        （右手柄正拖着文件管理器，头正在转）各截一次屏：回放进行中的画面
#   rc   回放改动过的轨迹 desk-drag-changed（事件流要和 r1 不同）
# SCENARIO=mr 时走另一组步骤（文件末尾之前的 mr_steps）：MR 桌面，链路帧是双倍宽，psl-spaced 用 Alpha 混合模式。
# 和 QEMU 场景的差别同 container-session.sh：没有输入设备，截屏用合成器截图，单元由本脚本代替 systemd 启停。
set -u
RES=/res; REC=/rec; TIMEOUTS=0
export XDG_RUNTIME_DIR=/tmp/rt HOME=/tmp/home
# 父目录 /tmp 已经有了：-m 只作用于最深一层，正是这两个目录
# shellcheck disable=SC2174
mkdir -p -m700 $XDG_RUNTIME_DIR $HOME
export WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1 SWAYSOCK=$XDG_RUNTIME_DIR/sway-ipc.sock
# 旧规则（三个应用自动打开），不是外壳：外壳的场景是 container-shell.sh
export PSL_DESKTOP_APP_WAIT_S=60 PSL_DESKTOP_SPACED_WAIT_S=60 PSL_SPACED_SHELL=0
LAYOUT=$HOME/.local/state/psl-desktop/layout
EVENTS=$XDG_RUNTIME_DIR/psl-desktop/events.jsonl
HMD=HEADLESS-1; SIM=/tmp/sim
# 链路模式：bypass（链路帧 3552x3840）；最后一步换成 dpu（链路帧 4160x2176，每只眼的画面向右转 90°，同 compositor 的 hmd-dpu 配置）；
# mr 是 bypass 加 MR 的 Alpha 载体（链路帧 7104x3840：左半是乘过 Alpha 的画面，右半是 Alpha 图，同 compositor 的 hmd-bypass-mr 配置）
set_mode() {
  MODE=$1; MR=0
  case "$1" in
    dpu) HMD_MODE=4160x2176; VIEW_ROT=right ;;
    mr)  MODE=bypass; MR=1; HMD_MODE=7104x3840; VIEW_ROT=none ;;
    *)   HMD_MODE=3552x3840; VIEW_ROT=none ;;
  esac
}
BLEND=auto      # psl-spaced 的环境混合模式（PSL_SPACED_BLEND）：auto = 运行时首选的那个
set_mode bypass
say() { echo "[replay $(date -u +%H:%M:%S)] $*"; }
wait_until() {   # wait_until <秒> <说明> <命令…>
  local t=$1 what=$2 i=0; shift 2
  while ! "$@" >/dev/null 2>&1; do
    i=$((i+1)); [ $i -ge $((t*5)) ] && { say "timeout $what (${t}s)"; TIMEOUTS=$((TIMEOUTS+1)); return 1; }
    sleep 0.2
  done
}
mono() { psl-spacectl status | sed -n 's/^clock mono_ns=\([0-9]*\)$/\1/p' | awk '{printf "%.3f", $1 / 1e9}'; }
# start_all <录制目录> <标签>
start_all() {
  local rec=$1 tag=$2
  rm -rf $SIM; mkdir -p $SIM
  COPRO_SIM_REPLAY=$rec/replay.bin /usr/lib/psl-desktop-tests/copro-sim-replay $SIM /tmp/copro-sim-$tag.transcript 2>> $RES/copro-sim.err &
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
    echo PICO_SWAN_DISPLAY_MODE=$MODE; echo PICO_SWAN_VIEW_ROT=$VIEW_ROT; [ "$MR" = 1 ] && echo PICO_SWAN_MR=1
    echo XRT_COMPOSITOR_SCALE_PERCENTAGE=100; echo XRT_COMPOSITOR_COMPUTE=0; echo XRT_COMPOSITOR_FORCE_WAYLAND=1; echo XRT_COMPOSITOR_XCB_FULLSCREEN=1
    echo PSL_XR_PATH_RESOLVED=window; } > $RES/monado-env-$tag.txt
  # 上面刚生成的环境文件，静态检查时还不存在
  # shellcheck source=/dev/null
  ( set -a; . $RES/monado-env-$tag.txt; set +a; sleep 1000000 | XRT_COMPOSITOR_LOG=info PICO_SWAN_LOG=info monado-service >> $RES/monado-$tag.log 2>&1 ) &
  wait_until 20 "monado-socket" test -S $XDG_RUNTIME_DIR/monado_comp_ipc
  wait_until 20 "simclock-socket" test -S $XDG_RUNTIME_DIR/pico_swan_simclock
  start_spaced $rec $tag
  export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus
  dbus-daemon --session --address=$DBUS_SESSION_BUS_ADDRESS --nofork >> $RES/dbus.log 2>&1 &
  wait_until 10 "dbus" test -S $XDG_RUNTIME_DIR/bus
  /usr/lib/psl-desktop/psl-desktop-session start >> $RES/session.log 2>&1 || say "psl-desktop-session start 失败"
}
# start_spaced <录制目录> <标签>：只起 psl-spaced（它从运行时目录里的记录接回已有的窗口）
start_spaced() {
  PSL_SPACED_SIM_CLOCK=1 PSL_SPACED_INPUT=gaze,hands,controllers PSL_SPACED_ROOM=$1/room.json PSL_SPACED_EVENTS=$EVENTS \
    PSL_SPACED_BLEND=$BLEND PSL_SPACED_FRAME_LOG=$RES/$2-frames.jsonl psl-spaced >> $RES/spaced-$2.log 2>&1 &
  wait_until 30 "spaced-socket" psl-spacectl status
}
stop_all() {
  /usr/lib/psl-desktop/psl-desktop-session stop >> $RES/session.log 2>&1
  pkill -x netsurf-gtk3; pkill -x foot; pkill -x thunar; pkill -x Thunar; pkill -x mako
  pkill -x psl-spaced; wait_until 20 "spaced-exit" sh -c '! pgrep -x psl-spaced'
  pkill -x monado-service; pkill -f 'sleep 1000000'; pkill -x sway; pkill -x dbus-daemon; pkill -x xfconfd; pkill -x copro-sim-repla  # 进程名只有 15 个字符
  wait_until 20 "sway-exit" sh -c '! pgrep -x sway && ! pgrep -x monado-service && ! pgrep -x dbus-daemon && ! pgrep -x copro-sim-repla'
  rm -f $SWAYSOCK $XDG_RUNTIME_DIR/monado_comp_ipc $XDG_RUNTIME_DIR/bus $XDG_RUNTIME_DIR/pico_swan_simclock
}
# 有 N 个窗口各占一个虚拟输出，都抓到并上传过画面
windows_ready() {
  local l; l=$(psl-spacectl list) || return 1
  [ "$(echo "$l" | grep -c '^window .* output=HEADLESS-[0-9]* .* uploads=[1-9]')" = "${1:-3}" ]
}
win_shown() { psl-spacectl list | grep -q "^window id=$1 .* output=HEADLESS-[0-9]* .* uploads=[1-9]"; }
win_gone() { psl-spacectl list | grep -q "^window id=$1 .* output=- "; }
app_shown() { swaymsg -t get_tree -r | grep -q "\"app_id\": *\"$1"; }
captures() { psl-spacectl list | sed -n 's/.* captures=\([0-9]*\) .*/\1/p' | paste -sd, -; }
settle() {
  local last="" same=0 i=0
  while [ $same -lt 15 ] && [ $i -lt 300 ]; do
    cur=$(captures); if [ "$cur" = "$last" ]; then same=$((same+1)); else same=0; last=$cur; fi
    i=$((i+1)); sleep 0.2
  done
}
# shot <名字>：窗口表、每个窗口的参考截图（应用窗口：合成器对它的虚拟输出的截图；psl-spaced 自己画的面板：它交出去的那份像素）、
# 窗口树，然后是头显输出的截屏
shot() {
  local name=$1 id out
  settle
  psl-spacectl list > $RES/$name-list.txt
  swaymsg -t get_tree -r > $RES/$name-tree.json
  sed -n 's/^window id=\([^ ]*\) .* output=\(HEADLESS-[0-9]*\) .*/\1 \2/p' $RES/$name-list.txt | while read -r id out; do
    grim -o "$out" -t ppm "$RES/$name-ref-$id.ppm" 2>> $RES/grim.err
  done
  grep ' builtin' $RES/$name-list.txt | grep -v ' hidden' | sed -n 's/^window id=\([^ ]*\) .*/\1/p' | while read -r id; do
    psl-spacectl dump "$id" "$RES/$name-ref-$id.ppm" >> $RES/dump.log 2>&1
  done
  sleep 0.5      # Monado 把最新的窗口内容合成进头显画面
  { echo "mono_before=$(mono)"; grim -o $HMD -t ppm $RES/$name.ppm 2>> $RES/grim.err; echo "mono_after=$(mono)"; echo "how=grim"; } > $RES/$name.meta
  psl-spacectl simclock status > $RES/$name-clock.txt
  say "shot $name"
}
replay_ended() { psl-spacectl simclock status | grep -q ' ended=1 '; }
keys_done() { psl-spacectl simclock status | grep -q ' keys_waiting=0 '; }
held_at() { psl-spacectl simclock status | grep -q " held=$1 "; }
# replay <录制名> <标签> <要不要截屏：1 / 0> [<要停住的帧…>]：从默认布局开始，摆好回放前的布局，回放，把结果收齐。
# 结束时会话还开着。给了要停住的帧时：回放走到那一帧就停下（psl-spaced 不再推进录制、不再读输入，画面照常提交），
# 截一次屏，再放行
replay() {
  local rec=$REC/$1 tag=$2 shots=$3 holds=${4:-} h
  rm -f $LAYOUT /tmp/typed.txt
  start_all $rec $tag
  wait_until 60 "windows-ready-$tag" windows_ready
  # 回放前的布局：浏览器贴到前墙上并固定，打开虚拟键盘；键盘焦点给终端（里面跑着 cat，打进来的每一行写进 /tmp/typed.txt）
  { psl-desktopctl snap browser wall.front 0 0.5; psl-desktopctl pin browser 1; psl-desktopctl vkbd show
    psl-desktopctl focus terminal; } > $RES/$tag-pre.txt 2>&1
  wait_until 20 "keyboard-shown-$tag" sh -c "psl-spacectl list | grep -q '^window id=keyboard .* uploads=[1-9]'"
  psl-spacectl status > $RES/$tag-status.txt
  psl-spacectl planes > $RES/$tag-planes.txt
  [ "$shots" = 1 ] && shot $tag-before
  psl-spacectl list > $RES/$tag-before-list.txt
  [ -z "$holds" ] || psl-spacectl simclock hold "${holds// /,}" > $RES/$tag-hold.txt 2>&1
  psl-spacectl simclock start > $RES/$tag-start.txt 2>&1
  for h in $holds; do
    wait_until 60 "held-$tag-$h" held_at "$h"
    shot $tag-hold-$h
    psl-spacectl simclock release >> $RES/$tag-hold.txt 2>&1
  done
  wait_until 120 "replay-ended-$tag" replay_ended
  wait_until 30 "keys-typed-$tag" keys_done
  wait_until 10 "typed-file-$tag" test -s /tmp/typed.txt
  psl-spacectl simclock status > $RES/$tag-clock.txt
  psl-spacectl list > $RES/$tag-after-list.txt
  cp $EVENTS $RES/$tag-events.jsonl
  cp $LAYOUT $RES/$tag-layout
  cp /tmp/typed.txt $RES/$tag-typed.txt 2>/dev/null
  [ "$shots" = 1 ] && shot $tag-after
  say "replay $tag done: $(cat $RES/$tag-clock.txt)"
}

# MR 桌面：链路帧 7104x3840。psl-spaced 不指定混合模式，运行时首选 Alpha 混合它就用 Alpha 混合。头停在录制的第 1 帧。
#   mr         三个窗口加虚拟键盘的面板，默认布局
#   mr-moved   用命令把终端右移 20 厘米、文件管理器缩到 0.8 倍之后
#   mr-opaque  反向：psl-spaced 改用不透明模式（PSL_SPACED_BLEND=opaque）重新起来，窗口之外的 Alpha 不再是 0
mr_steps() {
  set_mode mr
  rm -f $LAYOUT
  start_all $REC/desk-drag mr
  wait_until 60 "windows-ready-mr" windows_ready
  psl-desktopctl vkbd show > $RES/mr-pre.txt 2>&1
  wait_until 20 "keyboard-shown-mr" sh -c "psl-spacectl list | grep -q '^window id=keyboard .* uploads=[1-9]'"
  psl-spacectl status > $RES/mr-status.txt
  shot mr
  { psl-desktopctl slide terminal 0.20 0 0; psl-desktopctl scale files 0.8; } > $RES/mr-ops.txt 2>&1
  shot mr-moved
  pkill -x psl-spaced; wait_until 20 "spaced-exit-mr" sh -c '! pgrep -x psl-spaced'
  BLEND=opaque; start_spaced $REC/desk-drag mr-opaque; BLEND=auto
  wait_until 60 "windows-ready-mr-opaque" windows_ready
  psl-spacectl status > $RES/mr-opaque-status.txt
  shot mr-opaque
  stop_all
  cp $RES/monado-env-mr.txt $RES/monado-env.txt
  cp $REC/desk-drag/manifest.json $RES/recording-manifest.json
  { echo "input=ctl"; echo "timeouts=$TIMEOUTS"; } > $RES/steps.txt
  say "done, timeouts=$TIMEOUTS"
}

mkdir -p $HOME/Documents $HOME/Downloads $HOME/Pictures
if [ "${SCENARIO:-replay}" = mr ]; then mr_steps; exit 0; fi
# 这个场景里的终端不跑 shell，跑一个 cat：打进来的每一行写进 /tmp/typed.txt（检查虚拟键盘用）。其它两个应用和默认的一样
cat > /tmp/apps-replay.conf <<'C'
browser|netsurf-gtk3|1280x800|netsurf-gtk3 file:///usr/share/psl/desktop/start/blocks.html
terminal|psl-terminal|1024x768|foot --app-id psl-terminal -e sh -c 'echo psl-desktop test: typed lines go to /tmp/typed.txt; exec cat > /tmp/typed.txt'
files|thunar|1024x768|thunar
C
export PSL_DESKTOP_APPS=/tmp/apps-replay.conf
cp $REC/desk-drag/manifest.json $RES/recording-manifest.json

say "1. 回放 desk-drag（r1）"
replay desk-drag r1 1

say "2. 启动器：直接启动一个应用；再打开启动器的菜单，按数字键启动另一个"
psl-desktopctl launch terminal > $RES/launch-1.txt 2>&1
wait_until 30 "terminal-2" win_shown terminal-2
psl-spacectl list > $RES/launch-1-list.txt
# 新窗口出现在头的正前方。像用户那样把它挪到左上方的空处，再开下一个
{ psl-desktopctl move terminal-2 -0.73 2.01 -0.77; psl-desktopctl face terminal-2; } >> $RES/launch-1.txt 2>&1
psl-desktopctl launcher > $RES/launch-2.txt 2>&1
wait_until 30 "launcher-shown" win_shown launcher
wait_until 30 "launcher-app" app_shown psl-launcher
psl-spacectl list > $RES/launcher-list.txt
swaymsg -t get_tree -r > $RES/launcher-tree.json
sleep 1; psl-desktopctl vkbd key 3 >> $RES/launch-2.txt 2>&1     # 菜单的第 3 项（calendar：画面不会自己变）。键盘焦点在启动器的窗口上，用虚拟键盘按
wait_until 30 "calendar-2" win_shown calendar-2
wait_until 30 "calendar-2-app" app_shown psl-calendar-2-
wait_until 30 "launcher-closed" win_gone launcher
shot launch
cp $LAYOUT $RES/launch-layout

say "3. 多个窗口共用一个显示器：把 calendar 启动到 terminal-2 的显示器上"
psl-desktopctl launch calendar --on terminal-2 > $RES/shared.txt 2>&1
shot shared

say "4. 虚拟键盘：用命令按键；收起来"
psl-desktopctl focus terminal
for k in o k '>'; do psl-desktopctl vkbd key "$k" >> $RES/vkbd.txt 2>&1; done
wait_until 30 "keys-typed-cmd" keys_done
wait_until 10 "typed-file-cmd" sh -c '[ "$(wc -l < /tmp/typed.txt)" = 2 ]'
cp /tmp/typed.txt $RES/typed-cmd.txt 2>/dev/null
psl-desktopctl vkbd hide >> $RES/vkbd.txt 2>&1
psl-spacectl list > $RES/vkbd-hidden-list.txt

say "4b. 设置：改新窗口的距离和宽度、往启动器的列表里加一项；启动它；再打开设置的菜单按数字键换一档"
{ echo "default=$(psl-desktopctl settings get launch.distance) $(psl-desktopctl settings get launch.width)"
  echo "set-distance=$(psl-desktopctl settings set launch.distance 0.9 2>&1)"
  echo "set-width=$(psl-desktopctl settings set launch.width 0.4 2>&1)"
  echo "set-bad=$(psl-desktopctl settings set launch.distance 99 2>&1)"
  echo "set-unknown=$(psl-desktopctl settings set window.colour red 2>&1)"
  echo "add=$(psl-desktopctl settings launcher add note 640x400 0.5 "foot --app-id %APPID% -e sh -c 'echo psl settings test; exec sleep infinity'" 2>&1)"
} > $RES/settings.txt
psl-desktopctl settings list > $RES/settings-list.txt 2>&1
psl-desktopctl launch note > $RES/settings-launch.txt 2>&1
wait_until 30 "note-2" win_shown note-2
wait_until 30 "note-2-app" app_shown psl-note-2-
psl-spacectl list > $RES/settings-launch-list.txt
# 新窗口出现在头的正前方 0.9 米，挡着别的窗口：记下它的位置之后挪到右下方的空处
{ psl-desktopctl move note-2 0.45 0.95 -0.45; psl-desktopctl face note-2; } >> $RES/settings-launch.txt 2>&1
psl-desktopctl settings menu > $RES/settings-menu.txt 2>&1
wait_until 30 "settings-shown" win_shown settings
wait_until 30 "settings-app" app_shown psl-settings
psl-spacectl list > $RES/settings-menu-list.txt
swaymsg -t get_tree -r > $RES/settings-menu-tree.json
sleep 1; psl-desktopctl vkbd key 1 >> $RES/settings-menu.txt 2>&1      # 第 1 项换到下一档：0.90 → 1.20
wait_until 30 "settings-menu-changed" sh -c '[ "$(psl-desktopctl settings get launch.distance)" = 1.20 ]'
psl-desktopctl vkbd key q >> $RES/settings-menu.txt 2>&1
wait_until 30 "settings-closed" win_gone settings
psl-desktopctl settings list > $RES/settings-list-after-menu.txt 2>&1
cp $HOME/.config/psl-desktop/settings $RES/settings-file 2>/dev/null
cp $HOME/.config/psl-desktop/launcher.conf $RES/settings-launcher-file 2>/dev/null

say "4c. 通知：发一条桌面通知，它出现在空间里；关掉之后不再显示"
psl-spacectl list > $RES/notify-before-list.txt
{ notify-send -a psl-test -t 600000 "PSL desktop" "notification check"; echo "rc=$?"; } > $RES/notify-send.txt 2>&1
wait_until 30 "notification-shown" win_shown notifications
busctl --user call org.freedesktop.Notifications /fr/emersion/Mako fr.emersion.Mako ListNotifications > $RES/notify-daemon.txt 2>&1
shot extras
makoctl dismiss -a > $RES/notify-dismiss.txt 2>&1
wait_until 30 "notification-gone" win_gone notifications
psl-spacectl list > $RES/notify-after-list.txt
cp $LAYOUT $RES/extras-layout

say "5. 重启会话：贴在墙上的窗口和其它窗口的布局要恢复"
cp $LAYOUT $RES/layout-before-restart
stop_all
start_all $REC/desk-drag r1b
wait_until 60 "windows-ready-restored" windows_ready
psl-spacectl status > $RES/restored-status.txt
psl-spacectl list > $RES/restored-list.txt
cp $LAYOUT $RES/layout-after-restart
psl-desktopctl settings list > $RES/settings-list-restored.txt 2>&1
shot restored
stop_all

say "6. 同一段录制再回放一次（r2），中途停在第 95 帧和第 221 帧各截一次屏"
replay desk-drag r2 0 "95 221"
stop_all

say "7. 回放改动过的轨迹（rc）"
replay desk-drag-changed rc 0
cp $REC/desk-drag-changed/manifest.json $RES/recording-changed-manifest.json
stop_all

say "8. DPU 链路模式下的桌面：同一份布局，链路帧换成 4160x2176"
set_mode dpu
start_all $REC/desk-drag dpu
wait_until 60 "windows-ready-dpu" windows_ready
psl-spacectl status > $RES/dpu-status.txt
shot dpu

say "8b. 杀掉 psl-spaced 再起来（容器里没有 systemd，由本脚本重新启动它）：窗口要接回来，应用和 Monado 不受影响"
app_pids() { for n in netsurf-gtk3 foot thunar; do pgrep -x "$n" | head -n1; done | paste -sd, -; }
sp0=$(pgrep -x psl-spaced | head -n1); mo0=$(pgrep -x monado-service | head -n1); ap0=$(app_pids)
psl-spacectl list > $RES/recover-before-list.txt
kill -KILL "$sp0"; wait_until 20 "spaced-killed" sh -c '! pgrep -x psl-spaced'
start_spaced $REC/desk-drag dpu
wait_until 60 "windows-ready-recovered" windows_ready
psl-spacectl status > $RES/recover-status.txt
{ echo "spaced_pid_before=$sp0"; echo "spaced_pid_after=$(pgrep -x psl-spaced | head -n1)"
  echo "monado_pid_before=$mo0"; echo "monado_pid_after=$(pgrep -x monado-service | head -n1)"
  echo "apps_before=$ap0"; echo "apps_after=$(app_pids)"; } > $RES/recover.txt
shot dpu-recovered
stop_all

cp $RES/monado-env-r1.txt $RES/monado-env.txt
{ echo "input=ctl"; echo "timeouts=$TIMEOUTS"; } > $RES/steps.txt
say "done, timeouts=$TIMEOUTS"
