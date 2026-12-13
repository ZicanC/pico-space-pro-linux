#!/bin/bash
# M5.10 Venus：客体里由 compositor 测试包的 psl-comptest.service 运行（内核命令行 psl.comptest=venus）。
# 共享目录（9p，挂在 /run/psl-comptest）由 simulator/gpu/venus/run-guest.sh 准备：
#   guest/run.sh  本脚本      pkgs/  vulkan-virtio 包（和镜像里的 mesa 同版本）
#   bin/vkgpu-sample          results/  输出
# 内核命令行 psl.gpuphases=<规格> 时，样例测完后再按时段跑一遍（宿主同时抓 GPU 轨迹）；
# psl.gpulvp=1 时 phases 也用 Lavapipe 跑一遍（对照）。
set -u
SHARE=/run/psl-comptest; RES=$SHARE/results; BIN=$SHARE/bin/vkgpu-sample
mkdir -p "$RES"
say() { echo "PSL-GPU $*"; }
cmdarg() { sed -n "s/.*\\b$1=\\([^ ]*\\).*/\\1/p" /proc/cmdline; }
# ICD 清单的文件名按包实际装的找（Arch 的 vulkan-swrast 是 lvp_icd.<arch>.json，vulkan-virtio 是 virtio_icd.json）
LVP_ICD=$(ls /usr/share/vulkan/icd.d/lvp_icd*.json 2>/dev/null | head -n1)

say "begin $(date -u +%FT%TZ)"
{
  echo "kernel: $(uname -r) ($(uname -v))"
  echo "cmdline: $(cat /proc/cmdline)"
  pacman -Q mesa vulkan-swrast vulkan-icd-loader linux-api-headers 2>/dev/null
} > "$RES/guest-versions.txt"

# Venus 客体驱动：离线装同版本的 vulkan-virtio（依赖镜像里都有）。pacman 不行就直接解包。
pkg=""
for f in "$SHARE"/pkgs/vulkan-virtio-*.pkg.tar.*; do
  case "$f" in *.sig) ;; *) [ -f "$f" ] && { pkg=$f; break; } ;; esac
done
if [ -n "$pkg" ]; then
  if pacman -U --noconfirm "$pkg" > "$RES/pacman-vulkan-virtio.log" 2>&1; then
    say "vulkan-virtio installed by pacman"
  else
    bsdtar -xf "$pkg" -C / usr && say "vulkan-virtio extracted (pacman failed, see log)"
  fi
fi
pacman -Q vulkan-virtio >> "$RES/guest-versions.txt" 2>&1
# 第二轮：打过补丁的 Venus 驱动（mesa-job.sh 的产物，同一 Mesa 版本）盖在包里的同名文件上
if [ -f "$SHARE/pkgs/libvulkan_virtio.so" ]; then
  cp "$SHARE/pkgs/libvulkan_virtio.so" /usr/lib/libvulkan_virtio.so && say "patched libvulkan_virtio.so installed"
fi
sha256sum /usr/lib/libvulkan_virtio.so >> "$RES/guest-versions.txt" 2>&1
VN_ICD=$(ls /usr/share/vulkan/icd.d/virtio_icd*.json 2>/dev/null | head -n1)
{ echo "icd.d:"; ls -l /usr/share/vulkan/icd.d/; echo "LVP_ICD=$LVP_ICD VN_ICD=$VN_ICD"; } >> "$RES/guest-versions.txt" 2>&1

# 内核看到的 virtio-gpu 能力
{
  echo "== /dev/dri"; ls -l /dev/dri 2>&1
  echo "== dmesg virtio/drm"; dmesg | grep -Ei 'virtio[-_ ]gpu|\[drm\]|virgl|venus|blob' | head -n 60
  mount -t debugfs none /sys/kernel/debug 2>/dev/null
  for f in /sys/kernel/debug/dri/*/virtio-gpu-features /sys/kernel/debug/dri/*/virtio-gpu-host-visible-mm; do
    [ -r "$f" ] && { echo "== $f"; cat "$f"; }
  done
  echo "== lspci"; for d in /sys/bus/pci/devices/*; do echo "$(basename "$d") $(cat "$d/vendor") $(cat "$d/device")"; done
} > "$RES/guest-gpu-kernel.txt" 2>&1

run() {   # run <名字> <超时秒> <命令…>：记 stdout/stderr 和退出码
  local name=$1 t=$2; shift 2
  local t0; t0=$(date +%s.%N)
  timeout "$t" "$@" > "$RES/$name.out" 2> "$RES/$name.err"
  local rc=$?
  say "done $name rc=$rc secs=$(awk -v a="$t0" -v b="$(date +%s.%N)" 'BEGIN{printf "%.2f", b-a}')"
  echo "$rc" > "$RES/$name.rc"
}

if [ "$(cmdarg psl.gpudebug)" = 1 ]; then
  VK_LOADER_DEBUG=all VN_DEBUG=all VK_DRIVER_FILES=$VN_ICD run debug-vulkaninfo 120 vulkaninfo --summary
  MESA_LOG_LEVEL=debug VN_DEBUG=all VK_DRIVER_FILES=$VN_ICD run debug-venus-info 120 "$BIN" info
  ls -l /dev/dri /usr/lib/libvulkan_virtio.so > "$RES/debug-files.txt" 2>&1
  ldd /usr/lib/libvulkan_virtio.so >> "$RES/debug-files.txt" 2>&1
fi

# psl.gpushare=1（第二轮）：只测客体里跨进程共享图像（guest/vkshare-probe.c：两个进程、各自的 VkInstance，
# opaque fd 经 SCM_RIGHTS 传过去；子进程写、父进程读回逐像素比较。退出码 0 对、2 像素错、3 驱动不对、4 不支持）。
if [ "$(cmdarg psl.gpushare)" = 1 ]; then
  export MESA_SHADER_CACHE_DISABLE=true
  P=$SHARE/bin/vkshare-probe
  VK_DRIVER_FILES=$VN_ICD run share-vulkaninfo 120 vulkaninfo
  for a in "copy 256" "copy 1024" "clear 1024" "copy 2048"; do
    set -- $a
    VK_DRIVER_FILES=$VN_ICD run venus-share-$1-$2 180 "$P" --mode "$1" --size "$2" --frames 8 --expect venus
    VK_DRIVER_FILES=$LVP_ICD run lvp-share-$1-$2 300 "$P" --mode "$1" --size "$2" --frames 8 --expect lavapipe
  done
  if [ -x "$SHARE/bin/vkext-probe" ]; then   # 同一进程两个 VkDevice（gfxstream 会话的探针）
    VK_DRIVER_FILES=$VN_ICD run venus-share-sameproc 120 "$SHARE/bin/vkext-probe" opaque
  fi
  # 补丁驱动不许把原来的离屏样例弄坏
  VK_DRIVER_FILES=$VN_ICD run venus-all 600 "$BIN" all --expect venus
  dmesg > "$RES/dmesg.txt"; sync; say "end"; exit 0
fi

if [ -x "$BIN" ]; then
  export MESA_SHADER_CACHE_DISABLE=true
  # Venus：只接受 driverID 为 MESA_VENUS 的设备（--expect venus），否则退出码 3，绝不当成 GPU 通过
  MESA_LOG_LEVEL=debug VN_DEBUG=init,result VK_LOADER_DEBUG=error,warn VK_DRIVER_FILES=$VN_ICD run venus-info 120 "$BIN" info --expect venus
  VK_DRIVER_FILES=$VN_ICD run venus-all 600 "$BIN" all --expect venus
  VK_DRIVER_FILES=$VN_ICD run venus-render-1k 600 "$BIN" render --size 1024x1024 --reps 4 --inflight 2
  # 链路原始分辨率（bypass 3552x3840）一帧：渲染 + 拷到主机可见内存，逐像素检查
  VK_DRIVER_FILES=$VN_ICD run venus-render-link 600 "$BIN" render --size 3552x3840 --reps 6 --inflight 1 --expect venus
  VK_DRIVER_FILES=$VN_ICD run venus-render-link-l32 600 "$BIN" render --size 3552x3840 --reps 6 --inflight 1 --loops 32 --expect venus
  # Lavapipe 对照（同一输入）
  VK_LOADER_DEBUG=error,warn VK_DRIVER_FILES=$LVP_ICD run lvp-info 120 "$BIN" info --expect lavapipe
  VK_DRIVER_FILES=$LVP_ICD run lvp-all 600 "$BIN" all --expect lavapipe
  VK_DRIVER_FILES=$LVP_ICD run lvp-render-1k 600 "$BIN" render --size 1024x1024 --reps 4 --inflight 2
  VK_DRIVER_FILES=$LVP_ICD run lvp-render-link 600 "$BIN" render --size 3552x3840 --reps 6 --inflight 1 --expect lavapipe
  VK_DRIVER_FILES=$LVP_ICD run lvp-render-link-l32 600 "$BIN" render --size 3552x3840 --reps 6 --inflight 1 --loops 32 --expect lavapipe
  # 与 rutabaga/gfxstream 路线同参数的比较（docs/simulator/gpu-gfxstream.md 第 5 节）：psl.gpucmp=1
  if [ "$(cmdarg psl.gpucmp)" = 1 ]; then
    VK_DRIVER_FILES=$VN_ICD run venus-cmp-compute 600 "$BIN" compute --n 1048576 --rounds 4096 --reps 16 --expect venus --log "$RES/venus-cmp-compute.submits"
    VK_DRIVER_FILES=$VN_ICD run venus-cmp-render 600 "$BIN" render --size 1024x1024 --loops 8192 --reps 16 --inflight 1 --expect venus --log "$RES/venus-cmp-render.submits"
  fi
  # 跨设备图像共享（Monado 服务和客户端之间共享交换链的方式）：gfxstream 会话的探针
  # simulator/gpu/gfxstream/guest/vkext-probe.c（退出码 0 对、2 像素错、4 不支持）
  if [ -x "$SHARE/bin/vkext-probe" ]; then
    for h in opaque dmabuf; do
      VK_DRIVER_FILES=$VN_ICD run venus-share-$h 120 "$SHARE/bin/vkext-probe" $h
      VK_DRIVER_FILES=$LVP_ICD run lvp-share-$h 120 "$SHARE/bin/vkext-probe" $h
    done
  fi
  # 没指定 ICD 时加载器选到谁（记录，不判定）
  run default-info 120 "$BIN" info

  phases=$(cmdarg psl.gpuphases)
  pargs=$(cmdarg psl.gpuargs | tr ',' ' ')
  if [ -n "$phases" ]; then
    say "phases venus begin"
    # shellcheck disable=SC2086
    VK_DRIVER_FILES=$VN_ICD run venus-phases 900 "$BIN" phases "$phases" --expect venus --log "$RES/venus-phases.submits" $pargs
    say "phases venus end"
    if [ "$(cmdarg psl.gpulvp)" = 1 ]; then
      say "phases lavapipe begin"
      # shellcheck disable=SC2086
      VK_DRIVER_FILES=$LVP_ICD run lvp-phases 900 "$BIN" phases "$phases" --expect lavapipe --log "$RES/lvp-phases.submits" $pargs
      say "phases lavapipe end"
    fi
  fi
else
  say "no sample binary at $BIN"
fi
dmesg > "$RES/dmesg.txt"
sync
say "end"
