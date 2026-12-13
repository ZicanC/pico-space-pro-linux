#!/usr/bin/env bash
# 跑一个 QEMU 场景并判定：tests/run-qemu.sh window|lease
#   window  头显连接器是普通输出：开机 → 会话 → Wayland 客户端出图 → Monado（窗口）+ OpenXR 客户端，bypass 和 dpu 两种链路模式
#   lease   头显连接器带 non-desktop：2D 在虚拟桌面，Monado 经 DRM 租约直出，bypass 和 dpu
#   nopatch    内核不带头显补丁的参数、QEMU 的显卡直接给 3552x3840：窗口模式两种链路模式都出图（模式表里没有的那种走自定义模式回退）
#   mark-window / mark-lease  打开帧号标记带（PSL_FRAME_MARK=1）+ 眼标记图案，窗口 / 租约各一次（bypass）；连续截屏，
#              用 Stage B 的参考解码器 stageb-qemu/userspace/tools/frame-mark.py（只读）读回帧号
#   dfs-window / dfs-lease  DPU 模式下打开 DFS 编码和帧内元数据行（PICO_SWAN_DFS=1，实验格式）+ 坐标网格图案，窗口 / 租约；
#              元数据用 AP 侧的样本生成器 re/b15/ap_dfs_samples.py（只读）解码和检查
#   mr-window / mr-lease  MR 透视的 Alpha 载体（PICO_SWAN_MR=1，实验格式）：双倍宽链路帧，Bypass 7104x3840 和 DPU 8320x2176
#              各一次，窗口 / 租约。QEMU 的显卡要更多的宿主内存（一个 7104x3840 的缓冲 109 MB），客体内存也加大
#   mrq-window / mrq-lease  同 mr-*，但应用提交三个图层（投影 + 两个四边形）：合并图层后的 Alpha
#   swapchain-lease  租约路径上运行中创建交换链：超时之后 Monado 不能崩；放宽等待后创建成功
#   nodisplay  QEMU 不带显卡：合成器单元被启动条件跳过，系统状态 running（不是 degraded）
# 产物：out/results/<场景>/（串口、各进程日志、合成器的输出信息、截屏缩略图），日志 logs/qemu-<场景>.log、logs/check-<场景>.log
# 后端（M5.8）：默认在 Mac 上直接运行 Homebrew 的 qemu-system-aarch64（TCG）和检查器；PSL_BUILD_BACKEND=docker 时在
# psl-compositor-tools 容器里。QEMU_ACCEL=hvf 换成 HVF（只用来比较速度，判据仍按 TCG 定）。
source "$(dirname "$0")/../env.sh"
SC=${1:?用法: run-qemu.sh window|lease|nodisplay|nopatch|mark-window|mark-lease|dfs-window|dfs-lease|mr-window|mr-lease|swapchain-lease|mrq-window|mrq-lease}
case "$SC" in
  window) APPEND="virtio_gpu.psl_hmd=1" ;;
  lease)  APPEND="virtio_gpu.psl_hmd=1 virtio_gpu.psl_non_desktop=1" ;;
  debug|mark-window|dfs-window)  APPEND="virtio_gpu.psl_hmd=1" ;;
  mark-lease|dfs-lease)  APPEND="virtio_gpu.psl_hmd=1 virtio_gpu.psl_non_desktop=1" ;;
  mr-window|mrq-window)  APPEND="virtio_gpu.psl_hmd=1"; GPU="xres=1280,yres=720,max_hostmem=2147483648"; MEM=6144; : "${QEMU_TIMEOUT:=7200}" ;;
  mr-lease|swapchain-lease|mrq-lease)  APPEND="virtio_gpu.psl_hmd=1 virtio_gpu.psl_non_desktop=1"; GPU="xres=1280,yres=720,max_hostmem=2147483648"; MEM=6144; : "${QEMU_TIMEOUT:=7200}" ;;
  nodisplay) APPEND=""; GPU=none ;;
  nopatch) APPEND=""; GPU="xres=3552,yres=3840" ;;
  *) die "未知场景 $SC" ;;
esac
[ "$PSL_BUILD_BACKEND" = docker ] && tools_image
for f in "$OUT_DIR/kernel/Image" "$STAGEA_DIR/out/initramfs/psl-initramfs.cpio.lz4" "$OUT_DIR/rootfs/psl-compositor-rootfs-aarch64.ext4"; do
  [ -f "$f" ] || die "缺少 $f"
done
RES="$OUT_DIR/results/$SC"; rm -rf "$RES"; mkdir -p "$RES"
FM_DIR="${FRAME_MARK_DIR:-$PSL_WORK/stageb-qemu/userspace/tools}"; mkdir -p "$CACHE_DIR/empty"; [ -f "$FM_DIR/frame-mark.py" ] || FM_DIR="$CACHE_DIR/empty"
# AP 侧的样本生成器：只挂这一个文件（同目录下 Vivian 侧的那份不给检查器看）
AP_FILE="${AP_DFS_SAMPLES:-$PSL_WORK/re/b15/ap_dfs_samples.py}"; AP_MOUNT=()
[ -f "$AP_FILE" ] && AP_MOUNT=(-v "$AP_FILE:/ap/ap_dfs_samples.py:ro")
wait_load
if [ "$PSL_BUILD_BACKEND" != docker ]; then
  # Mac 上原生的 QEMU（Homebrew，默认 TCG：和容器里同一套判据；QEMU_ACCEL=hvf 只用来试速度）。容器里 /share 是
  # guest/（只读）+ results/ 两个挂载，这里 9p 只能共享一个目录：放一份 guest/ 的副本，跑完把 results/ 移到 out/results/<场景>
  SHARE="$OUT_DIR/qemu-share/$SC"; rm -rf "$SHARE"; mkdir -p "$SHARE"; cp -R "$COMP_DIR/tests/guest" "$SHARE/guest"; mkdir "$SHARE/results"
  command -v "${PSL_QEMU:-qemu-system-aarch64}" >/dev/null || die "没有 qemu-system-aarch64（brew install qemu）"
  set +e
  "$HOST_PYTHON" -B "$COMP_DIR/tests/in-container/orchestrate.py" --scenario "$SC" --kernel "$OUT_DIR/kernel/Image" \
     --initrd "$STAGEA_DIR/out/initramfs/psl-initramfs.cpio.lz4" --rootfs "$OUT_DIR/rootfs/psl-compositor-rootfs-aarch64.ext4" \
     --share "$SHARE" --qmp "/tmp/psl-comp-$$.sock" --accel "${QEMU_ACCEL:-tcg}" --gpu "${GPU:-xres=1280,yres=720}" --append "$APPEND" \
     --mem "${MEM:-3072}" --timeout "${QEMU_TIMEOUT:-3000}" 2>&1 | tee "$LOG_DIR/qemu-$SC.log"
  qrc=${PIPESTATUS[0]}
  rmdir "$RES"; mv "$SHARE/results" "$RES"; rm -rf "$SHARE"
  KEEP_PPM="${KEEP_PPM:-0}" FRAME_MARK_TOOL="$FM_DIR/frame-mark.py" AP_DFS_SAMPLES="$AP_FILE" \
    "$HOST_PYTHON" -B "$COMP_DIR/tests/in-container/checks.py" "$SC" "$RES" 2>&1 | tee "$LOG_DIR/check-$SC.log"
  crc=${PIPESTATUS[0]}
  set -e
  [ "$qrc" = 0 ] || log "QEMU 没有正常走完（退出码 ${qrc}）"
  [ "$qrc" = 0 ] && [ "$crc" = 0 ]
  exit
fi
set +e
docker run --rm --platform "$DOCKER_PLATFORM" \
  -v "$OUT_DIR/kernel:/k:ro" -v "$STAGEA_DIR/out/initramfs:/i:ro" -v "$OUT_DIR/rootfs:/r:ro" \
  -v "$COMP_DIR/tests/guest:/share/guest:ro" -v "$RES:/share/results" -v "$COMP_DIR/tests/in-container:/t:ro" \
  "$TOOLS_IMAGE" python3 /t/orchestrate.py --scenario "$SC" --kernel /k/Image --initrd /i/psl-initramfs.cpio.lz4 \
     --rootfs /r/psl-compositor-rootfs-aarch64.ext4 --gpu "${GPU:-xres=1280,yres=720}" --append "$APPEND" \
     --mem "${MEM:-3072}" --timeout "${QEMU_TIMEOUT:-3000}" 2>&1 | tee "$LOG_DIR/qemu-$SC.log"
qrc=${PIPESTATUS[0]}
docker run --rm --platform "$DOCKER_PLATFORM" -e KEEP_PPM="${KEEP_PPM:-0}" -v "$RES:/res" -v "$COMP_DIR/tests/in-container:/t:ro" -v "$FM_DIR:/fm:ro" ${AP_MOUNT[@]+"${AP_MOUNT[@]}"} \
  "$TOOLS_IMAGE" python3 /t/checks.py "$SC" /res 2>&1 | tee "$LOG_DIR/check-$SC.log"
crc=${PIPESTATUS[0]}
set -e
[ "$qrc" = 0 ] || log "QEMU 没有正常走完（退出码 ${qrc}）"
[ "$qrc" = 0 ] && [ "$crc" = 0 ]
