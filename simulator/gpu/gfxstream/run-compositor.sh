#!/usr/bin/env bash
# M5.10.5: run one compositor test scenario (compositor/tests, the same guest script, host orchestrator
# and checker) with Monado and the OpenXR client on the gfxstream Vulkan driver.
#
#   simulator/gpu/gfxstream/run-compositor.sh <scenario> [gfxstream|lavapipe]
#     scenario: window | lease | mark-window | mark-lease | mrq-window | mrq-lease … (compositor/tests/run-qemu.sh)
#
# What differs from compositor/tests/run-qemu.sh (native branch), all at run time, nothing in the repo:
#   - QEMU is the rutabaga build (build-host.sh), through qemu-rutabaga.sh, which turns the
#     orchestrator's "virtio-gpu-pci,<props>" into "virtio-gpu-rutabaga-pci,gfxstream-vulkan=on,…,<props>"
#     and sets the host Vulkan (MoltenVK) environment. With "lavapipe" the same binary keeps virtio-gpu-pci
#     (control: same QEMU build, CPU Vulkan in the guest).
#   - The share holds a copy of compositor/tests/guest/ with one block inserted after the session is up:
#     Mesa's gfxstream ICD (vulkan-gfxstream 26.3.1) is copied to /run/psl-gfxstream and set as the only
#     ICD (VK_DRIVER_FILES) for the user manager (monado.service), Monado's extra env file and every
#     as_psl client. No other ICD is visible, so a CPU fallback fails instead of passing.
#   - HVF (the orchestrator's --accel hvf), as the interactive simulator runs.
# PSL_GFX_PROBE (shell assignments, see below) turns the run into a short probe: session up, one
# Monado + psl-xr-bars run with the given env, Monado's journal collected, power off; no checker.
# Results: <gfxstream root>/compositor/<time>-<scenario>-<backend>/ (results/, qemu.log, check.log).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../../.." && pwd)"
SC=${1:?用法: run-compositor.sh <场景> [gfxstream|lavapipe]}
BACKEND=${2:-gfxstream}
build_dir="${PSL_BUILD_DIR:-$(cd "$repo/.." && pwd)/pico-space-linux-build.nosync}"
work="$build_dir/work"
root="${PSL_GFXSTREAM_ROOT:-$work/gpu/gfxstream}"
comp="$repo/compositor"
case "$SC" in
  window|mark-window|dfs-window) APPEND="virtio_gpu.psl_hmd=1"; GPU="xres=1280,yres=720"; MEM=3072 ;;
  lease|mark-lease|dfs-lease) APPEND="virtio_gpu.psl_hmd=1 virtio_gpu.psl_non_desktop=1"; GPU="xres=1280,yres=720"; MEM=3072 ;;
  mr-window|mrq-window) APPEND="virtio_gpu.psl_hmd=1"; GPU="xres=1280,yres=720,max_hostmem=2147483648"; MEM=6144 ;;
  mr-lease|mrq-lease|swapchain-lease) APPEND="virtio_gpu.psl_hmd=1 virtio_gpu.psl_non_desktop=1"; GPU="xres=1280,yres=720,max_hostmem=2147483648"; MEM=6144 ;;
  *) echo "未知场景 $SC" >&2; exit 2 ;;
esac
out="$root/compositor/$(date +%Y%m%d-%H%M%S)-$SC-$BACKEND"
share="$out/share"
mkdir -p "$share/results" "$share/icd"
cp -R "$comp/tests/guest" "$share/guest"
if [ "$BACKEND" = gfxstream ]; then
  cp "$root/guest/vulkan-gfxstream/usr/lib/libvulkan_gfxstream.so" "$share/icd/"
  cp "$root/guest/vulkan-gfxstream/usr/share/vulkan/icd.d/gfxstream_vk_icd.json" "$share/icd/"
fi

python3 - "$share/guest/run.sh" <<'PY'
import sys, pathlib
p = pathlib.Path(sys.argv[1]); s = p.read_text()
anchor = 'wait_until 150 "boot-session" session_ready ||'
i = s.index(anchor); j = s.index("\n", i) + 1
block = r'''# --- M5.10 gfxstream: inserted into a runtime copy by simulator/gpu/gfxstream/run-compositor.sh ---
if [ -f $SHARE/icd/gfxstream_vk_icd.json ]; then
  mkdir -p /run/psl-gfxstream && cp $SHARE/icd/* /run/psl-gfxstream/ && chmod -R a+rX /run/psl-gfxstream
  GFX_ICD=/run/psl-gfxstream/gfxstream_vk_icd.json
  sed -i 's#"library_path": *"[^"]*"#"library_path": "/run/psl-gfxstream/libvulkan_gfxstream.so"#' $GFX_ICD
else   # lavapipe control: the same insertion, pinned to the image's lvp ICD
  GFX_ICD=$(ls /usr/share/vulkan/icd.d/lvp_icd*.json | head -1)
fi
uctl set-environment VK_DRIVER_FILES=$GFX_ICD VK_ICD_FILENAMES=$GFX_ICD
as_psl() { uenv env VK_DRIVER_FILES=$GFX_ICD VK_ICD_FILENAMES=$GFX_ICD SWAYSOCK=$RT/sway-ipc.sock WAYLAND_DISPLAY="$(wd)" "$@"; }
uenv env VK_DRIVER_FILES=$GFX_ICD vulkaninfo --summary > "$RES/gfxstream-vulkaninfo.txt" 2>&1
say "gfxstream icd=$GFX_ICD vulkaninfo rc=$? device=$(sed -n 's/.*deviceName *= *//p' $RES/gfxstream-vulkaninfo.txt | head -1 | tr ' ' _)"
if [ -f $SHARE/guest/gfx-probe ]; then   # probe only: one Monado + client run with debug logs, then stop
  . $SHARE/guest/gfx-probe
  sim_on
  for kv in ${GFX_MONADO_ENV:-}; do echo "$kv" >> /run/psl-comptest-env/monado-sim.env; done
  cp /run/psl-comptest-env/monado-sim.env "$RES/gfx-monado-sim.env"
  since=$(date '+%Y-%m-%d %H:%M:%S')
  as_psl env ${GFX_CLIENT_ENV:-} timeout ${GFX_CLIENT_TIMEOUT:-180} psl-xr-bars --frames ${GFX_FRAMES:-30} ${GFX_CLIENT_ARGS:-} > "$RES/gfx-client.log" 2>&1
  say "gfx-probe client rc=$?"
  sleep 2
  cp $RT/psl-compositor/monado.env "$RES/gfx-monado.env" 2>/dev/null
  uctl stop monado.service
  journalctl --no-pager -o short-monotonic _SYSTEMD_USER_UNIT=monado.service --since "$since" > "$RES/gfx-monado.log" 2>&1
  journalctl --no-pager -b -o short-monotonic > "$RES/journal.txt" 2>&1
  dmesg > "$RES/dmesg.txt" 2>&1
  say "end $SC"; exit 0
fi
# --- end M5.10 ---
'''
s = s[:j] + block + s[j:]
old = "PICO_SWAN_ENABLE=1\nE\n"
assert s.count(old) == 1, "sim_on heredoc anchor"
s = s.replace(old, "PICO_SWAN_ENABLE=1\nE\n  echo \"VK_DRIVER_FILES=$GFX_ICD\" >> /run/psl-comptest-env/monado-sim.env\n  echo \"VK_ICD_FILENAMES=$GFX_ICD\" >> /run/psl-comptest-env/monado-sim.env\n")
p.write_text(s)
PY

# PSL_GFX_PROBE="GFX_MONADO_ENV='XRT_LOG=debug' GFX_FRAMES=30 …": stop after one Monado + client run (debug logs)
[ -n "${PSL_GFX_PROBE:-}" ] && printf '%s\n' "$PSL_GFX_PROBE" > "$share/guest/gfx-probe"
export PSL_QEMU="$here/qemu-rutabaga.sh" PSL_GPU_BACKEND="$BACKEND" PSL_GFXSTREAM_ROOT="$root"
FM_DIR="$work/stageb-qemu/userspace/tools"
AP_FILE="$work/re/b15/ap_dfs_samples.py"
set +e
python3 -B "$comp/tests/in-container/orchestrate.py" --scenario "$SC" --kernel "$work/compositor/out/kernel/Image" \
  --initrd "$work/stageA/out/initramfs/psl-initramfs.cpio.lz4" --rootfs "$work/compositor/out/rootfs/psl-compositor-rootfs-aarch64.ext4" \
  --share "$share" --qmp "/tmp/psl-gfx-$$.sock" --accel hvf --gpu "$GPU" --append "$APPEND" \
  --mem "$MEM" --timeout "${QEMU_TIMEOUT:-3000}" > "$out/qemu.log" 2>&1
qrc=$?
mv "$share/results" "$out/results"
KEEP_PPM="${KEEP_PPM:-0}" FRAME_MARK_TOOL="$FM_DIR/frame-mark.py" AP_DFS_SAMPLES="$AP_FILE" \
  python3 -B "$comp/tests/in-container/checks.py" "$SC" "$out/results" > "$out/check.log" 2>&1
crc=$?
set -e
echo "qemu_rc=$qrc check_rc=$crc" > "$out/rc.txt"
grep -E 'PSL-COMPTEST (gfxstream|begin|end|timeout)' "$out/qemu.log" | head -20 || true
tail -15 "$out/check.log"
echo "$out qemu_rc=$qrc check_rc=$crc"
