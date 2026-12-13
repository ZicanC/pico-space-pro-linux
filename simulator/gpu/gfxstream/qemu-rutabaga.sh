#!/usr/bin/env bash
# PSL_QEMU wrapper for compositor/tests/in-container/orchestrate.py (used by run-compositor.sh):
# runs the rutabaga QEMU from build-host.sh. With PSL_GPU_BACKEND=gfxstream (default) every
# "-device virtio-gpu-pci,<props>" becomes "virtio-gpu-rutabaga-pci,gfxstream-vulkan=on,hostmem=…,wsi=surfaceless,<props>"
# and the host Vulkan environment points gfxstream at Homebrew's loader + MoltenVK; with
# PSL_GPU_BACKEND=lavapipe the arguments pass through unchanged (plain virtio-gpu-pci).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../../.." && pwd)"
root="${PSL_GFXSTREAM_ROOT:-$(cd "$repo/.." && pwd)/pico-space-linux-build.nosync/work/gpu/gfxstream}"
q="$root/prefix/bin/qemu-system-aarch64"
args=(-L "$root/src/qemu-11.1.4/pc-bios")
prev=
for a in "$@"; do
  if [ "${PSL_GPU_BACKEND:-gfxstream}" = gfxstream ] && [ "$prev" = -device ] && [[ "$a" == virtio-gpu-pci* ]]; then
    rest=${a#virtio-gpu-pci}
    a="virtio-gpu-rutabaga-pci,gfxstream-vulkan=on,hostmem=${PSL_GFX_HOSTMEM:-2G},wsi=surfaceless${rest}"
  fi
  args+=("$a"); prev=$a
done
if [ "${PSL_GPU_BACKEND:-gfxstream}" = gfxstream ]; then
  export VK_DRIVER_FILES=/opt/homebrew/etc/vulkan/icd.d/MoltenVK_icd.json VK_ICD_FILENAMES=/opt/homebrew/etc/vulkan/icd.d/MoltenVK_icd.json
  export ANDROID_EMU_VK_LOADER_PATH=/opt/homebrew/lib/libvulkan.1.dylib MVK_CONFIG_LOG_LEVEL=${MVK_CONFIG_LOG_LEVEL:-2}
  export MVK_CONFIG_VK_SEMAPHORE_SUPPORT_STYLE=0 MVK_CONFIG_USE_METAL_ARGUMENT_BUFFERS=${PSL_MVK_ARGBUF:-0} MVK_CONFIG_USE_MTLHEAP=1
fi
echo "[qemu-rutabaga] $q ${args[*]}" >&2
exec "$q" "${args[@]}"
