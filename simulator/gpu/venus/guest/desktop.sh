#!/bin/bash
# M5.10 Venus 第 4 步：空间桌面（快速模式）里让 Monado 用指定的 Vulkan 驱动。
# 由 psl-comptest.service 运行（内核命令行 psl.comptest=interactive-fast）；共享目录由 run-guest.sh --desktop 准备：
#   guest/run.sh              本脚本
#   guest/interactive-run.sh  simulator/interactive/guest/run.sh 原样拷贝（不改），或
#   guest/desktop-run.sh      desktop/tests/guest/run.sh 原样拷贝（desktop-check.sh 用；同目录还有 replay.sh）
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
# 第二轮：打过补丁的 Venus 驱动（mesa-job.sh，同一 Mesa 版本，跨进程共享用 opaque fd）盖在包里的同名文件上
[ -f "$SHARE/pkgs/libvulkan_virtio.so" ] && cp "$SHARE/pkgs/libvulkan_virtio.so" /usr/lib/libvulkan_virtio.so && say "patched libvulkan_virtio.so installed"
LVP_ICD=$(ls /usr/share/vulkan/icd.d/lvp_icd*.json 2>/dev/null | head -n1)
VN_ICD=$(ls /usr/share/vulkan/icd.d/virtio_icd*.json 2>/dev/null | head -n1)
# profile-gpu.py：客体包 psl-gpu-venus（和 psl displaytest --gpu venus 同一个包：/usr/lib/psl-venus/ + 独立 ICD）
gv=""
for f in "$SHARE"/pkgs/psl-gpu-venus-*.pkg.tar.*; do
  case "$f" in *.sig) ;; *) [ -f "$f" ] && { gv=$f; break; } ;; esac
done
if [ -n "$gv" ]; then
  pacman -U --noconfirm "$gv" > "$RES/pacman-psl-gpu-venus.log" 2>&1 || bsdtar -xf "$gv" -C / usr
  [ -f /usr/share/psl-venus/psl_venus_icd.json ] && VN_ICD=/usr/share/psl-venus/psl_venus_icd.json && say "psl-gpu-venus installed"
fi
case "$(cmdarg psl.gpumonado)" in
  venus) ICD=$VN_ICD ;;
  lvp) ICD=$LVP_ICD ;;
  *) ICD= ;;
esac
say "monado icd=${ICD:-default}"
# Venus：租约下的扫描输出固定 dumb。Venus 经 Mesa 的公共 WSI 报告 VK_KHR_display / VK_EXT_acquire_drm_display，
# LEASE_SCANOUT=auto 会选 vulkan，但在 virtio-gpu 上 vkCreateSwapchainKHR 报 VK_ERROR_FEATURE_NOT_PRESENT（desk 第一次租约运行）。
# 渲染仍在 GPU 上，上屏走 Monado 的 direct_wayland_dumb（每帧读回再拷进 dumb buffer）。窗口路径不受影响。
if [ "$(cmdarg psl.gpumonado)" = venus ]; then
  sed -i 's/^LEASE_SCANOUT=.*/LEASE_SCANOUT=dumb/' /etc/psl/compositor.conf
  sed -i 's/^PSL_LEASE_SCANOUT=.*/PSL_LEASE_SCANOUT=dumb/' "$RT/psl-compositor/state.env" 2>/dev/null
  say "lease scanout forced to dumb: $(grep '^LEASE_SCANOUT=' /etc/psl/compositor.conf)"
fi
if [ -n "$ICD" ]; then
  # 所有用户服务（monado、psl-spaced、桌面应用）都继承：管理器级别的环境
  mkdir -p /run/systemd/user.conf.d
  printf '[Manager]\nDefaultEnvironment=VK_DRIVER_FILES=%s MESA_SHADER_CACHE_DISABLE=true\n' "$ICD" > /run/systemd/user.conf.d/50-psl-gpu.conf
  # 管理器已经起来了：直接设进去（之后重启的服务拿到新值；interactive-run.sh 会重启 Monado）
  uenv systemctl --user set-environment VK_DRIVER_FILES="$ICD" MESA_SHADER_CACHE_DISABLE=true 2>/dev/null
fi
{ uname -r; pacman -Q mesa vulkan-virtio vulkan-swrast psl-gpu-venus 2>&1; sha256sum /usr/lib/libvulkan_virtio.so /usr/lib/psl-venus/libvulkan_virtio.so 2>&1; echo "ICD=$ICD"; } > "$RES/gpu-desktop-versions.txt"

# 接下来跑谁：desktop-check.sh 放的 desktop-run.sh（desktop/tests/guest/run.sh 原样）优先，否则交互模式的脚本
NEXT=$SHARE/guest/desktop-run.sh; [ -f "$NEXT" ] || NEXT=$SHARE/guest/interactive-run.sh

# Monado 起来以后记录它实际用的设备。交互模式的脚本就绪时会写 results/ready.txt（之前可能重启过 Monado）：
# 等它出现再记，记的就是就绪以后在跑的那个 monado-service
(
  for _ in $(seq 1 2400); do pgrep -x monado-service >/dev/null && break; sleep 1; done
  if [ "$NEXT" = "$SHARE/guest/interactive-run.sh" ]; then
    for _ in $(seq 1 1800); do [ -f "$RES/ready.txt" ] && break; sleep 1; done
    sleep 5
  else
    sleep 20
  fi
  [ -x /usr/lib/psl-venus/psl-venus-device ] && [ -n "$ICD" ] && \
    VK_DRIVER_FILES="$ICD" /usr/lib/psl-venus/psl-venus-device > "$RES/gpu-device.txt" 2>&1
  journalctl --no-pager -o short-monotonic _UID=1000 2>/dev/null | grep -iE 'venus|llvmpipe|lavapipe|Virtio-GPU|deviceName|Selected|GPU|vk_|VkResult|error' | head -n 200 > "$RES/monado-device.txt"
  uenv systemctl --user show-environment > "$RES/user-env.txt" 2>&1
  pid=$(pgrep -x monado-service | head -n1)
  [ -n "$pid" ] && { tr '\0' '\n' < /proc/$pid/environ | grep -E '^VK_|^MESA' > "$RES/monado-env.txt"; grep -E 'vulkan_(virtio|lvp)|libvulkan' /proc/$pid/maps | awk '{print $6}' | sort -u > "$RES/monado-maps.txt"; }
  # psl-spaced（桌面的 OpenXR 应用，也是 Vulkan 客户端）用的驱动
  sp=$(pgrep -x psl-spaced | head -n1)
  [ -n "$sp" ] && grep -E 'vulkan_(virtio|lvp)|libvulkan' /proc/$sp/maps | awk '{print $6}' | sort -u > "$RES/spaced-maps.txt"
  say "device-recorded"
) &

exec bash "$NEXT" "${1:-interactive-fast}"
