#!/bin/bash
# psl-sdk 容器里（psl 用户，没有 systemd）：headless 的 sway + Monado（合成位姿源，窗口上屏到 3552x3840 的虚拟输出）
# + 空间桌面，按 QEMU 场景同样的步骤走一遍，结果文件的名字也相同（判定见 checks.py 的 container 场景）。
# 和 QEMU 场景的差别：没有输入设备（操作直接调 psl-desktopctl），截屏用合成器截图，单元由本脚本代替 systemd 启停。
set -u
RES=/res; TIMEOUTS=0
export XDG_RUNTIME_DIR=/tmp/rt HOME=/tmp/home
# 父目录 /tmp 已经有了：-m 只作用于最深一层，正是这两个目录
# shellcheck disable=SC2174
mkdir -p -m700 $XDG_RUNTIME_DIR $HOME
export WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1 SWAYSOCK=$XDG_RUNTIME_DIR/sway-ipc.sock
# 旧规则（三个应用自动打开），不是外壳
export PSL_SPACED_FRAME_LOG=$RES/frames.jsonl PSL_DESKTOP_APP_WAIT_S=60 PSL_DESKTOP_SPACED_WAIT_S=60 PSL_SPACED_SHELL=0
LAYOUT=$HOME/.local/state/psl-desktop/layout
HMD=HEADLESS-1
say() { echo "[container $(date -u +%H:%M:%S)] $*"; }
wait_until() {   # wait_until <秒> <说明> <命令…>
  local t=$1 what=$2 i=0; shift 2
  while ! "$@" >/dev/null 2>&1; do
    i=$((i+1)); [ $i -ge $((t*5)) ] && { say "timeout $what (${t}s)"; TIMEOUTS=$((TIMEOUTS+1)); return 1; }
    sleep 0.2
  done
}
mono() { psl-spacectl status | sed -n 's/^clock mono_ns=\([0-9]*\)$/\1/p' | awk '{printf "%.3f", $1 / 1e9}'; }
start_all() {
  cat > /tmp/sway.conf <<C
xwayland disable
swaybg_command -
default_border none
default_floating_border none
focus_follows_mouse no
focus_on_window_activation none
output $HMD mode 3552x3840 position 0 0 scale 1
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
  # Monado：环境和 psl-xr-env 给窗口上屏、bypass 链路模式生成的一样，数据源换成驱动自带的合成位姿源
  { echo PICO_SWAN_SOURCE=synthetic; echo PICO_SWAN_ENABLE=1; echo PICO_SWAN_DISPLAY_MODE=bypass; echo PICO_SWAN_VIEW_ROT=none
    echo XRT_COMPOSITOR_SCALE_PERCENTAGE=100; echo XRT_COMPOSITOR_COMPUTE=0; echo XRT_COMPOSITOR_FORCE_WAYLAND=1; echo XRT_COMPOSITOR_XCB_FULLSCREEN=1
    echo PSL_XR_PATH_RESOLVED=window; } > $RES/monado-env.txt
  ( set -a; . $RES/monado-env.txt; set +a; sleep 1000000 | XRT_COMPOSITOR_LOG=info monado-service >> $RES/monado.log 2>&1 ) &
  wait_until 20 "monado-socket" test -S $XDG_RUNTIME_DIR/monado_comp_ipc
  start_spaced
  # 会话总线要一直在（Thunar、xfconfd 靠它；真正的会话里是 systemd 用户实例的总线）
  export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus
  dbus-daemon --session --address=$DBUS_SESSION_BUS_ADDRESS --nofork >> $RES/dbus.log 2>&1 &
  wait_until 10 "dbus" test -S $XDG_RUNTIME_DIR/bus
  /usr/lib/psl-desktop/psl-desktop-session start >> $RES/session.log 2>&1 || say "psl-desktop-session start 失败"
}
start_spaced() {
  psl-spaced >> $RES/spaced.log 2>&1 &
  wait_until 30 "spaced-socket" psl-spacectl status
}
stop_all() {
  /usr/lib/psl-desktop/psl-desktop-session stop >> $RES/session.log 2>&1
  pkill -x netsurf-gtk3; pkill -x foot; pkill -x thunar; pkill -x Thunar; pkill -x mako
  pkill -x psl-spaced; wait_until 20 "spaced-exit" sh -c '! pgrep -x psl-spaced'
  pkill -x monado-service; pkill -f 'sleep 1000000'; pkill -x sway; pkill -x dbus-daemon; pkill -x xfconfd
  wait_until 20 "sway-exit" sh -c '! pgrep -x sway && ! pgrep -x monado-service && ! pgrep -x dbus-daemon'
  rm -f $SWAYSOCK $XDG_RUNTIME_DIR/monado_comp_ipc $XDG_RUNTIME_DIR/bus
}
app_pids() { for n in netsurf-gtk3 foot thunar; do pgrep -x "$n" | head -n1; done | paste -sd, -; }   # thunar 的进程名是小写
# 三个窗口都抓到并上传过画面，而且画面已经稳定（连续 3 秒没有新的抓取）
windows_ready() {
  local l; l=$(psl-spacectl list) || return 1
  [ "$(echo "$l" | grep -c '^window .* output=HEADLESS-[0-9]* .* uploads=[1-9]')" = "${1:-3}" ]
}
captures() { psl-spacectl list | sed -n 's/.* captures=\([0-9]*\) .*/\1/p' | paste -sd, -; }
settle() {
  local last="" same=0 i=0
  while [ $same -lt 15 ] && [ $i -lt 300 ]; do
    cur=$(captures); if [ "$cur" = "$last" ]; then same=$((same+1)); else same=0; last=$cur; fi
    i=$((i+1)); sleep 0.2
  done
}
# shot <名字>：窗口表、每个窗口的参考截图、窗口树，然后是头显输出的截屏（前后各记一次单调时钟）
shot() {
  local name=$1 id out
  settle
  psl-spacectl list > $RES/$name-list.txt
  swaymsg -t get_tree -r > $RES/$name-tree.json
  sed -n 's/^window id=\([^ ]*\) .* output=\(HEADLESS-[0-9]*\) .*/\1 \2/p' $RES/$name-list.txt | while read -r id out; do
    grim -o "$out" -t ppm "$RES/$name-ref-$id.ppm" 2>> $RES/grim.err
  done
  sleep 0.5      # Monado 把最新的窗口内容合成进头显画面
  { echo "mono_before=$(mono)"; grim -o $HMD -t ppm $RES/$name.ppm 2>> $RES/grim.err; echo "mono_after=$(mono)"; echo "lag=3"; echo "how=grim"; } > $RES/$name.meta
  say "shot $name"
}

cp /etc/psl/desktop/default-layout $RES/default-layout
mkdir -p $HOME/Documents $HOME/Downloads $HOME/Pictures      # 文件管理器打开主目录：里面要有东西可看
say "1. 启动（布局文件不存在）"
start_all
psl-spacectl status > $RES/initial-status.txt
wait_until 60 "windows-ready" windows_ready
shot initial

say "2. 移动和缩放（没有输入设备：直接调 psl-desktopctl）"
{ psl-desktopctl focus terminal
  psl-desktopctl slide focused 0.10 0 0; psl-desktopctl slide focused 0.10 0 0; psl-desktopctl scale focused 1.25
  psl-desktopctl focus next
  psl-desktopctl slide focused 0 0.10 0; psl-desktopctl scale focused 0.8
  psl-desktopctl pixels files 1200 700; } > $RES/ops.txt 2>&1
wait_until 30 "files-resized" sh -c "psl-spacectl list | grep -q 'id=files .* captured=1200x700'"
shot moved

say "3. 固定"
{ echo "pin-set=$(psl-desktopctl pin browser 1 2>&1 | head -c 2)"
  echo "slide-while-pinned=$(psl-desktopctl slide browser 0.3 0 0 2>&1)"
  echo "scale-while-pinned=$(psl-desktopctl scale browser 2 2>&1)"; } > $RES/pin.txt
psl-spacectl list > $RES/pin-list.txt

say "4. 重启会话"
cp $LAYOUT $RES/layout-before-restart
pids_before=$(app_pids)
stop_all
{ echo "pids_before=$pids_before"
  echo "stopped=$([ -z "$(pgrep -x sway; pgrep -x psl-spaced; pgrep -x monado-service)" ] && echo 1 || echo 0)"
  echo "apps-gone=$([ -z "$(app_pids)" ] && echo 1 || echo 0)"; } > $RES/restart.txt
start_all
wait_until 60 "windows-ready-restored" windows_ready
psl-spacectl status > $RES/restored-status.txt
cp $LAYOUT $RES/layout-after-restart
echo "pids_after=$(app_pids)" >> $RES/restart.txt
shot restored

say "5. 关掉文件管理器"
pkill -x thunar; pkill -x Thunar
wait_until 20 "thunar-gone" sh -c "! swaymsg -t get_tree -r | grep -q '\"app_id\": *\"thunar\"'"
shot missing

say "6. 布局文件损坏"
pkill -x psl-spaced; wait_until 20 "spaced-exit" sh -c '! pgrep -x psl-spaced'
echo "this is not a layout" > $LAYOUT
start_spaced
psl-spacectl status > $RES/corrupt-status.txt
psl-spacectl list > $RES/corrupt-list.txt

{ echo "input=ctl"; echo "timeouts=$TIMEOUTS"; } > $RES/steps.txt
: > $RES/failed-user-units.txt
stop_all
say "done, timeouts=$TIMEOUTS"
