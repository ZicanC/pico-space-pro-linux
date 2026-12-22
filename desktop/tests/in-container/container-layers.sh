#!/bin/bash
# 运行时画图层画得对不对（container-run.sh 装好包之后以 psl 用户运行）：headless 的 sway + Monado（合成位姿源，窗口上屏），
# 没有桌面。layers.c 一个场景一个场景地交图层，layers.py 截屏，按 OpenXR 规范算出每个点应有的颜色来比。
# 外壳的动画（颜色缩放）和环境（equirect2 图层）靠这些。它自己判定，最后一行 RESULT container-layers …。
set -u
RES=/res HMD=HEADLESS-1
export XDG_RUNTIME_DIR=/tmp/rt HOME=/tmp/home
# 父目录 /tmp 已经有了：-m 只作用于最深一层，正是这两个目录
# shellcheck disable=SC2174
mkdir -p -m700 $XDG_RUNTIME_DIR $HOME
export WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1 SWAYSOCK=$XDG_RUNTIME_DIR/sway-ipc.sock
wait_until() {   # wait_until <秒> <说明> <命令…>
  local t=$1 what=$2 i=0; shift 2
  while ! "$@" >/dev/null 2>&1; do
    i=$((i+1)); [ $i -lt $((t*5)) ] || { echo "等不到 $what（${t} 秒）"; exit 1; }
    sleep 0.2
  done
}
cc -std=c11 -Wall -Wextra -Werror -O1 -D_DEFAULT_SOURCE /t/layers.c -o /tmp/layers -lopenxr_loader -lvulkan || exit 1
cat > /tmp/sway.conf <<C
xwayland disable
default_border none
output $HMD mode 3552x3840 position 0 0 scale 1
workspace xr output $HMD
for_window [app_id="openxr"] fullscreen enable
C
sway -c /tmp/sway.conf >> $RES/sway.log 2>&1 &
wait_until 20 sway test -S $SWAYSOCK
for s in "$XDG_RUNTIME_DIR"/wayland-*; do [[ ${s##*/} =~ ^wayland-[0-9]*$ ]] && { export WAYLAND_DISPLAY=${s##*/}; break; }; done
( export PICO_SWAN_SOURCE=synthetic PICO_SWAN_ENABLE=1 PICO_SWAN_DISPLAY_MODE=bypass PICO_SWAN_VIEW_ROT=none PSL_FRAME_MARK=1 PSL_FRAME_MARK_ORIGIN=bl \
    XRT_COMPOSITOR_SCALE_PERCENTAGE=100 XRT_COMPOSITOR_COMPUTE=0 XRT_COMPOSITOR_FORCE_WAYLAND=1 XRT_COMPOSITOR_XCB_FULLSCREEN=1 XRT_COMPOSITOR_LOG=info
  sleep 1000000 | monado-service >> $RES/monado.log 2>&1 ) &
wait_until 20 Monado test -S $XDG_RUNTIME_DIR/monado_comp_ipc
timeout 300 python3 -B /t/layers.py /tmp/layers $RES; rc=$?
pkill -x monado-service; pkill -f 'sleep 1000000'; pkill -x sway
exit $rc
