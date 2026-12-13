#!/bin/bash
# M5.10 Venus 第 4 步：桌面就绪后在 sway 上跑 Vulkan Wayland 客户端（vkcube），分别用 Venus 和 Lavapipe，
# 看交换链 / 窗口呈现能不能走通，并截下 vkcube 自己的画面比较。由 interactive-run.sh 的 cmd/ 钩子以 root 运行
# （run-guest.sh --cmd）。vkcube 放到新建的 headless 输出上全屏（不被 Monado 的全屏窗口挡住），grim 截那个输出。
# 输出：results/vkcube-<驱动>.png、results/vkcube-<驱动>.log（宿主比较两张图）。
RT=${RT:-/run/user/1000}
RES=/run/psl-comptest/results
uenv() { setpriv --reuid=1000 --regid=1000 --init-groups env HOME=/home/psl USER=psl XDG_RUNTIME_DIR=$RT DBUS_SESSION_BUS_ADDRESS=unix:path=$RT/bus "$@"; }
wd=$(uenv systemctl --user show-environment 2>/dev/null | sed -n 's/^WAYLAND_DISPLAY=//p')
sw() { uenv env SWAYSOCK=$RT/sway-ipc.sock swaymsg "$@"; }
outs() { sw -t get_outputs -r | grep -o '"name": "[^"]*"' | cut -d'"' -f4 | sort; }
VN_ICD=$(ls /usr/share/vulkan/icd.d/virtio_icd*.json | head -n1)
LVP_ICD=$(ls /usr/share/vulkan/icd.d/lvp_icd*.json | head -n1)
echo "WAYLAND_DISPLAY=$wd"
for d in venus lvp; do
  icd=$VN_ICD; [ $d = lvp ] && icd=$LVP_ICD
  echo "== vkcube $d"
  before=$(outs)
  sw create_output >/dev/null
  out=$(comm -13 <(echo "$before") <(outs) | head -n1)
  echo "output=$out"
  uenv env WAYLAND_DISPLAY="$wd" VK_DRIVER_FILES="$icd" MESA_LOG_LEVEL=debug VN_DEBUG=init,result,wsi \
    vkcube --wsi wayland > "$RES/vkcube-$d.log" 2>&1 &
  pid=$!
  sleep 4
  vpid=$(pgrep -n -x vkcube)
  sw "[pid=$vpid] move container to output $out" >/dev/null
  sw "[pid=$vpid] fullscreen enable" >/dev/null
  sleep 4
  alive=0; kill -0 "$vpid" 2>/dev/null && alive=1
  uenv env WAYLAND_DISPLAY="$wd" grim -o "$out" /tmp/vkcube-$d.png && cp /tmp/vkcube-$d.png "$RES/vkcube-$d.png"
  echo "vkcube pid=$vpid alive_after_8s=$alive grim_rc=$?"
  kill "$vpid" 2>/dev/null; wait "$pid" 2>/dev/null
  sw output "$out" unplug >/dev/null
  tail -n 5 "$RES/vkcube-$d.log"
done
