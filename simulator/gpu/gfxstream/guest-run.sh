#!/bin/bash
# Guest side of run-guest.py (runs as root from psl-comptest.service, share at /run/psl-comptest).
# Records the guest identity (kernel, Mesa, DRM features), pins the Vulkan loader to exactly one
# ICD for the chosen backend, dumps vulkaninfo, then runs samples/run.sh if the host staged one.
set -u
S=/run/psl-comptest
R=$S/results
mkdir -p "$R"
set -a; . "$S/guest/env"; set +a
say() { echo "PSL-GPU $* greal=$(date +%s.%N)"; echo "$* greal=$(date +%s.%N)" >>"$R/steps.log"; }

say "backend=$PSL_GPU_BACKEND kernel=$(uname -r)"
{
  echo "kernel $(uname -r)"
  pacman -Q mesa vulkan-icd-loader vulkan-tools libdrm 2>/dev/null
  echo "## /dev/dri"; ls -l /dev/dri 2>&1
  echo "## dmesg virtio/drm"; dmesg | grep -iE 'virtio.?gpu|\[drm\]' 2>&1
  echo "## /sys/kernel/debug/dri/*/virtio-gpu-features"
  mount -t debugfs none /sys/kernel/debug 2>/dev/null
  cat /sys/kernel/debug/dri/*/virtio-gpu-features 2>&1
  cat /sys/kernel/debug/dri/*/virtio-gpu-host-visible-mm 2>&1
} >"$R/guest-identity.txt" 2>&1

case "$PSL_GPU_BACKEND" in
  gfxstream) icd=$S/icd/gfxstream_vk_icd.json ;;
  lavapipe)  icd=$(ls /usr/share/vulkan/icd.d/lvp_icd*.json | head -1) ;;
  *) say "unknown backend"; exit 2 ;;
esac
# VK_DRIVER_FILES replaces the loader's search: no other ICD can be enumerated, so a CPU fallback
# would show up as "no device", never as a GPU pass.
export VK_DRIVER_FILES="$icd" VK_ICD_FILENAMES="$icd"
unset VK_ADD_DRIVER_FILES
say "icd=$icd"

timeout 60 vulkaninfo --summary >"$R/vulkaninfo-summary.txt" 2>&1; rc=$?
say "vulkaninfo-summary rc=$rc"
grep -E 'deviceName|driverName|driverInfo|driverID|deviceType|apiVersion' "$R/vulkaninfo-summary.txt" | sed 's/^/PSL-GPU   /'
timeout 60 vulkaninfo >"$R/vulkaninfo.txt" 2>&1
say "vulkaninfo rc=$?"

# Shared samples (simulator/gpu/samples, built by its build.sh): vkgpu-sample with an identity gate,
# so a run on the wrong driver exits 3 instead of counting as a pass.
V=$S/samples/vkgpu-sample
if [ -f "$V" ]; then
  chmod +x "$V" 2>/dev/null || { cp "$V" /tmp/vkgpu-sample && chmod +x /tmp/vkgpu-sample && V=/tmp/vkgpu-sample; }
  sha256sum "$V" >"$R/vkgpu-sample.sha256"
  exp=$PSL_GPU_BACKEND
  # Negative check of the identity gate: asking for the other driver must give exit code 3.
  other=lavapipe; [ "$exp" = lavapipe ] && other=gfxstream
  "$V" info --expect "$other" >"$R/gate-negative.out" 2>&1
  say "gate expect=$other rc=$? (want 3)"
  # Our own identity check on the VkDriverId the loader reported (independent of the sample's gate).
  did=$(sed -n 's/.*driverID *= *//p' "$R/vulkaninfo-summary.txt" | head -1)
  say "identity driverID=$did"
  for step in ${PSL_SAMPLE_STEPS:-info compute render}; do
    case "$step" in
      info)    args="info" ;;
      compute) args="compute ${PSL_COMPUTE_ARGS:-}" ;;
      render)  args="render ${PSL_RENDER_ARGS:-}" ;;
      render2) args="render --inflight 2 ${PSL_RENDER_ARGS:-}" ;;
      phases)  args="phases ${PSL_PHASES:-idle:10,compute:10,idle:10,render:10,idle:10} --log $R/phases-submits.log ${PSL_PHASE_ARGS:-}" ;;
      ext-opaque|ext-dmabuf)
        say "phase $step start"
        timeout 120 "$S/samples/vkext-probe" "${step#ext-}" ${PSL_EXT_ARGS:-} >"$R/$step.out" 2>&1
        say "phase $step end rc=$?"
        sed 's/^/PSL-GPU   /' "$R/$step.out" | tail -n 14
        continue ;;
      *) say "unknown sample step $step"; continue ;;
    esac
    say "phase sample-$step start"
    t0=$(date +%s%N)
    # shellcheck disable=SC2086
    timeout "${PSL_SAMPLES_TIMEOUT:-900}" "$V" $args --expect "$exp" >"$R/sample-$step.out" 2>"$R/sample-$step.err"
    rc=$?
    t1=$(date +%s%N)
    say "phase sample-$step end rc=$rc seconds=$(awk -v a="$t0" -v b="$t1" 'BEGIN{printf "%.3f", (b-a)/1e9}')"
    tail -n 15 "$R/sample-$step.out" "$R/sample-$step.err" | sed 's/^/PSL-GPU   /'
  done
fi
dmesg >"$R/dmesg.txt" 2>&1
say "done"
