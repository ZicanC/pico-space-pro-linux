#!/bin/bash
# M5.10 Venus 第 4 步：空间桌面（快速模式）里让 Monado 用指定的 Vulkan 驱动。
# 由 psl-comptest.service 运行（内核命令行 psl.comptest=interactive-fast）；共享目录由 run-guest.sh --desktop 准备：
#   guest/run.sh              本脚本
#   guest/interactive-run.sh  simulator/interactive/guest/run.sh 原样拷贝（不改）
#   bin/                      交互模式的客体程序（copro-sim、shim.so、psl-simdrive）
#   pkgs/                     vulkan-virtio
# 内核命令行 psl.gpumonado=venus|lvp 选 Monado（和 psl-spaced 等其他 Vulkan 客户端）的 ICD：
# 用运行时 drop-in 给 psl 用户的 systemd 管理器设 VK_DRIVER_FILES（不改包里的单元）。
set -u
SHARE=/run/psl-comptest; RES=$SHARE/results; RT=/run/user/1000
mkdir -p "$RES"
say() { echo "PSL-GPU $*"; }
cmdarg() { sed -n "s/.*\\b$1=\\([^ ]*\\).*/\\1/p" /proc/cmdline; }
uenv() { setpriv --reuid=1000 --regid=1000 --init-groups env HOME=/home/psl USER=psl XDG_RUNTIME_DIR=$RT DBUS_SESSION_BUS_ADDRESS=unix:path=$RT/bus "$@"; }

pkg=""
for f in "$SHARE"/pkgs/vulkan-virtio-*.pkg.tar.*; do
  case "$f" in *.sig) ;; *) [ -f "$f" ] && { pkg=$f; break; } ;; esac
done
[ -n "$pkg" ] && { pacman -U --noconfirm "$pkg" > "$RES/pacman-vulkan-virtio.log" 2>&1 || bsdtar -xf "$pkg" -C / usr; }
LVP_ICD=$(ls /usr/share/vulkan/icd.d/lvp_icd*.json 2>/dev/null | head -n1)
VN_ICD=$(ls /usr/share/vulkan/icd.d/virtio_icd*.json 2>/dev/null | head -n1)
case "$(cmdarg psl.gpumonado)" in
  venus) ICD=$VN_ICD ;;
  lvp) ICD=$LVP_ICD ;;
  *) ICD= ;;
esac
say "monado icd=${ICD:-default}"
if [ -n "$ICD" ]; then
  # 所有用户服务（monado、psl-spaced、桌面应用）都继承：管理器级别的环境
  mkdir -p /run/systemd/user.conf.d
  printf '[Manager]\nDefaultEnvironment=VK_DRIVER_FILES=%s MESA_SHADER_CACHE_DISABLE=true\n' "$ICD" > /run/systemd/user.conf.d/50-psl-gpu.conf
  # 管理器已经起来了：直接设进去（之后重启的服务拿到新值；interactive-run.sh 会重启 Monado）
  uenv systemctl --user set-environment VK_DRIVER_FILES="$ICD" MESA_SHADER_CACHE_DISABLE=true 2>/dev/null
fi
{ uname -r; pacman -Q mesa vulkan-virtio vulkan-swrast 2>&1; echo "ICD=$ICD"; } > "$RES/gpu-desktop-versions.txt"

# 就绪后（interactive-run.sh 打 "PSL-COMPTEST ready"）记录 Monado 实际用的设备
(
  for _ in $(seq 1 900); do [ -s "$RES/ready.txt" ] && break; sleep 1; done
  sleep 5
  journalctl --no-pager -o short-monotonic _UID=1000 2>/dev/null | grep -iE 'venus|llvmpipe|lavapipe|Virtio-GPU|deviceName|Selected|GPU|vk_|VkResult|error' | head -n 200 > "$RES/monado-device.txt"
  uenv systemctl --user show-environment > "$RES/user-env.txt" 2>&1
  pid=$(pgrep -x monado-service | head -n1)
  [ -n "$pid" ] && { tr '\0' '\n' < /proc/$pid/environ | grep -E '^VK_|^MESA' > "$RES/monado-env.txt"; grep -E 'vulkan_(virtio|lvp)|libvulkan' /proc/$pid/maps | awk '{print $6}' | sort -u > "$RES/monado-maps.txt"; }
  say "device-recorded"
) &

exec bash "$SHARE/guest/interactive-run.sh" "${1:-interactive-fast}"
