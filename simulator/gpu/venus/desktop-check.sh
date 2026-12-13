#!/bin/bash
# M5.10 Venus 第二轮：用 desktop/ 自己的 QEMU 场景和判定器（desktop/tests/in-container/{orchestrate,checks}.py，
# 只读调用，不改）跑空间桌面，Monado 和全部 Vulkan 客户端用 Venus（或 Lavapipe 对照）。
#
#   simulator/gpu/venus/desktop-check.sh <场景> venus|lvp [--timeout 秒]
#     场景：desktop-window（窗口上屏）| desktop-lease（DRM 租约）| desktop-replay | desktop-replay-lease |
#           desktop-mr | desktop-mr-lease（MR：Alpha 混合、多图层）——与 desktop/tests/run-qemu.sh 同名同参数
#
# 和 desktop/tests/run-qemu.sh 的差别只有三处，其余（内核命令行、显卡尺寸、内存、步骤、判据）照抄：
#   1. QEMU：build-host.sh 编的 QEMU（Venus 补丁）。orchestrate.py 写死 "-device virtio-gpu-pci,<gpu>"，
#      所以 PSL_QEMU 指向一个小包装（本脚本生成），它把这一个参数换成
#      virtio-gpu-gl-pci,venus=on,blob=on,hostmem=2G,<gpu>，别的参数原样传。lvp 对照也用同一个 QEMU 和同一块设备。
#   2. 内核：kernel-job.sh 编的 Venus 变体（合成器测试内核 + blob 对齐、部分映射回移；合成器的 psl_hmd 补丁都在）。
#   3. 客体：guest/desktop.sh 先装 vulkan-virtio 并盖上补丁版 libvulkan_virtio.so（mesa-job.sh），用户 systemd 管理器的
#      VK_DRIVER_FILES 指向所选 ICD（psl.gpumonado=venus|lvp），再原样运行 desktop/tests/guest/run.sh。
# 加速：HVF（-cpu host）。desktop/ 的判据按 TCG 定，这里只用来看画面是否正确，不出性能结论。
# 产物：WORK/gpu/venus/desk/<时间>-<场景>-<gpu>/（results/、qemu.log、check.log、run.json）
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../../.." && pwd)
WORK=${PSL_WORK:-$(cd "$REPO/../pico-space-linux-build.nosync/work" && pwd)}
G=$WORK/gpu/venus
SC=${1:?用法: desktop-check.sh <场景> venus|lvp [--timeout 秒]}
GPU_SEL=${2:?venus 或 lvp}
shift 2
TMO=7200
while [ $# -gt 0 ]; do case $1 in --timeout) TMO=$2; shift 2 ;; *) echo "未知参数 $1" >&2; exit 1 ;; esac; done
case "$GPU_SEL" in venus|lvp) ;; *) echo "第二个参数是 venus 或 lvp" >&2; exit 1 ;; esac

# 与 desktop/tests/run-qemu.sh 相同的场景参数
GPU="xres=1280,yres=720"; MEM=4096
case "$SC" in
  desktop-window|desktop-replay) APPEND="virtio_gpu.psl_hmd=1" ;;
  desktop-lease|desktop-replay-lease) APPEND="virtio_gpu.psl_hmd=1 virtio_gpu.psl_non_desktop=1" ;;
  desktop-mr) APPEND="virtio_gpu.psl_hmd=1"; GPU="xres=1280,yres=720,max_hostmem=2147483648"; MEM=6144 ;;
  desktop-mr-lease) APPEND="virtio_gpu.psl_hmd=1 virtio_gpu.psl_non_desktop=1"; GPU="xres=1280,yres=720,max_hostmem=2147483648"; MEM=6144 ;;
  *) echo "未知场景 $SC" >&2; exit 1 ;;
esac
# 本任务的资源上限是每台虚拟机 4 GB：MR 场景 desktop/ 给 6 GB（Lavapipe 下 7104x3840 的缓冲都在客体内存里），
# 这里压到 4 GB（Venus 下图像在宿主内存）；Lavapipe 对照如果因此失败，单独记下
[ "$MEM" -gt 4096 ] && MEM=4096
REC=$WORK/desktop/out/recordings
case "$SC" in desktop-replay*|desktop-mr*) [ -f "$REC/desk-drag/replay.bin" ] || { echo "没有录制 $REC/desk-drag（desktop/tests/make-recordings.sh）" >&2; exit 1; } ;; esac

QEMU=$G/build/qemu/qemu-system-aarch64
KERNEL=$G/kernel/Image
INITRD=$WORK/stageA/out/initramfs/psl-initramfs.cpio.lz4
ROOTFS=$WORK/desktop/out/rootfs/psl-desktop-rootfs-aarch64.ext4
for f in "$QEMU" "$KERNEL" "$INITRD" "$ROOTFS" "$G/mesa/libvulkan_virtio.so"; do
  [ -f "$f" ] || { echo "缺少 $f" >&2; exit 1; }
done
pgrep -f "qemu-system-aarch64.*psl-venus" >/dev/null && { echo "已有一台 Venus 虚拟机在跑（同一时间只开一台）" >&2; exit 1; }

RUN=$G/desk/$(date +%Y%m%d-%H%M%S)-$SC-$GPU_SEL
SH=$RUN/share
mkdir -p "$SH/guest" "$SH/pkgs" "$SH/results"
cp "$HERE/guest/desktop.sh" "$SH/guest/run.sh"
cp "$REPO/desktop/tests/guest/run.sh" "$SH/guest/desktop-run.sh"
cp "$REPO/desktop/tests/guest/replay.sh" "$SH/guest/replay.sh"
[ -d "$REC" ] && cp -R "$REC" "$SH/rec"
cp "$G"/guest-pkgs/vulkan-virtio-*.pkg.tar.xz "$SH/pkgs/"
cp "$G/mesa/libvulkan_virtio.so" "$SH/pkgs/"
chmod -R a+rwX "$SH"

# QEMU 包装：只换 virtio-gpu-pci 这一个设备参数
WRAP=$RUN/qemu-venus
cat > "$WRAP" <<EOF
#!/bin/bash
args=()
for a in "\$@"; do
  case "\$a" in virtio-gpu-pci,*) a="virtio-gpu-gl-pci,venus=on,blob=on,hostmem=2G,\${a#virtio-gpu-pci,}" ;; esac
  args+=("\$a")
done
export DYLD_FALLBACK_LIBRARY_PATH=$G/prefix/lib:/opt/homebrew/lib
exec "$QEMU" -name psl-venus-desk "\${args[@]}" -d guest_errors -D "$RUN/qemu-guest-errors.log"
EOF
chmod +x "$WRAP"

{ echo "{"
  echo "  \"scenario\": \"$SC\", \"gpu\": \"$GPU_SEL\", \"append\": \"$APPEND psl.gpumonado=$GPU_SEL\","
  echo "  \"gpu_args\": \"virtio-gpu-gl-pci,venus=on,blob=on,hostmem=2G,$GPU\", \"mem\": $MEM, \"smp\": 4, \"accel\": \"hvf\","
  echo "  \"qemu_sha256\": \"$(shasum -a 256 "$QEMU" | cut -d' ' -f1)\","
  echo "  \"kernel_sha256\": \"$(shasum -a 256 "$KERNEL" | cut -d' ' -f1)\","
  echo "  \"rootfs_sha256\": \"$(shasum -a 256 "$ROOTFS" | cut -d' ' -f1)\","
  echo "  \"libvulkan_virtio_sha256\": \"$(shasum -a 256 "$G/mesa/libvulkan_virtio.so" | cut -d' ' -f1)\","
  echo "  \"started\": \"$(date -u +%FT%TZ)\""
  echo "}"; } > "$RUN/run.json"

echo "运行目录 $RUN"
set +e
PSL_QEMU=$WRAP python3 -B "$REPO/desktop/tests/in-container/orchestrate.py" --scenario "$SC" --kernel "$KERNEL" \
  --initrd "$INITRD" --rootfs "$ROOTFS" --share "$SH" --qmp "/tmp/psl-venus-$(id -u)-desk.sock" --accel hvf \
  --append "$APPEND psl.gpumonado=$GPU_SEL" --gpu "$GPU" --mem "$MEM" --timeout "$TMO" > "$RUN/qemu.log" 2>&1
qrc=$?
FM=$WORK/stageb-qemu/userspace/tools/frame-mark.py
KEEP_PPM=1 FRAME_MARK_TOOL=$FM REC_DIR=$REC python3 -B "$REPO/desktop/tests/in-container/checks.py" "$SC" "$SH/results" > "$RUN/check.log" 2>&1
crc=$?
set -e
echo "orchestrate rc=$qrc checks rc=$crc" | tee -a "$RUN/check.log"
tail -n 25 "$RUN/check.log"
[ "$qrc" = 0 ] && [ "$crc" = 0 ]
