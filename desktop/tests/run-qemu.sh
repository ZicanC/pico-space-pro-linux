#!/usr/bin/env bash
# 跑一个 QEMU 场景并判定：tests/run-qemu.sh desktop-window|desktop-lease
#   desktop-window  头显连接器是普通输出：Monado 在 sway 里开全屏窗口，bypass 链路帧 3552x3840（先做的路径）
#   desktop-lease   头显连接器带 non-desktop：Monado 经 DRM 租约直出，同样的步骤
#   desktop-replay  回放一段录制（tests/make-recordings.sh 生成）：头部位姿、注视、手、手柄来自录制，按帧推进；
#                   注视加捏合、手柄射线加扳机拖窗口；事件流；贴墙的窗口；启动器；虚拟键盘；共用显示器；DPU 链路模式。
#                   还有设置、通知，以及回放进行中（停在指定帧）的画面。窗口上屏。步骤见 tests/guest/replay.sh
#   desktop-replay-lease  同 desktop-replay，走 DRM 租约。给 monado-service 设 PSL_VK_CMD_WAIT_ATTEMPTS=1800（运行中创建交换链）
#   desktop-mr / desktop-mr-lease  MR 桌面（PROFILE=hmd-bypass-mr，链路帧 7104x3840）：psl-spaced 用 Alpha 混合模式，背景透明，
#                   窗口上屏 / DRM 租约。QEMU 的显卡要更多的宿主内存（一个 7104x3840 的缓冲 109 MB），客体内存也加大
#   desktop-shell   外壳：看和捏的一段操作（录制 shell-tour），和容器场景 container-shell 相同，这里由 systemd 的单元启动。窗口上屏。
#                   步骤见 tests/guest/shell.sh
# 步骤：启动空间桌面（布局文件不存在）→ 三个应用上屏 → 键盘移动和缩放两个窗口、往终端里打字 → 固定 → 重启会话 →
#       关掉一个应用 → 布局文件损坏。判定见 tests/in-container/checks.py。
# 内核和 initramfs 用 compositor 和 stageA 的（只读）；rootfs 是本目录在 compositor 的测试 rootfs 上叠出来的。
# 产物：out/results/<场景>/，日志 logs/qemu-<场景>.log、logs/check-<场景>.log
# 后端（M5.8）：默认在 Mac 上直接运行 Homebrew 的 qemu-system-aarch64（TCG）和检查器；PSL_BUILD_BACKEND=docker 时在
# psl-desktop-tools 容器里。QEMU_ACCEL=hvf 换成 HVF（只用来比较速度，判据仍按 TCG 定）。
source "$(dirname "$0")/../env.sh"
SC=${1:?用法: run-qemu.sh desktop-window|desktop-lease|desktop-replay|desktop-replay-lease|desktop-mr|desktop-mr-lease|desktop-shell}
GPU="xres=1280,yres=720"; MEM=4096
REC="$OUT_DIR/recordings"; mkdir -p "$REC"
case "$SC" in
  desktop-window) APPEND="virtio_gpu.psl_hmd=1" ;;
  desktop-lease)  APPEND="virtio_gpu.psl_hmd=1 virtio_gpu.psl_non_desktop=1" ;;
  desktop-replay|desktop-shell) APPEND="virtio_gpu.psl_hmd=1" ;;
  desktop-replay-lease) APPEND="virtio_gpu.psl_hmd=1 virtio_gpu.psl_non_desktop=1" ;;
  desktop-mr) APPEND="virtio_gpu.psl_hmd=1"; GPU="xres=1280,yres=720,max_hostmem=2147483648"; MEM=6144 ;;
  desktop-mr-lease) APPEND="virtio_gpu.psl_hmd=1 virtio_gpu.psl_non_desktop=1"; GPU="xres=1280,yres=720,max_hostmem=2147483648"; MEM=6144 ;;
  *) die "未知场景 $SC" ;;
esac
case "$SC" in
  desktop-replay*|desktop-mr*) [ -f "$REC/desk-drag/replay.bin" ] || die "先生成录制：tests/make-recordings.sh" ;;
  desktop-shell) [ -f "$REC/shell-tour/plan.json" ] || die "先生成录制：tests/make-recordings.sh" ;;
esac
[ -z "${READY_WAIT_S:-}" ] || APPEND="$APPEND psl.deskwait=$READY_WAIT_S"     # 等三个窗口就绪的上限（秒），默认 2400
[ "$PSL_BUILD_BACKEND" = docker ] && tools_image
KERNEL="$COMP_DIR/out/kernel/Image"; INITRD="$STAGEA_DIR/out/initramfs/psl-initramfs.cpio.lz4"; ROOTFS="$OUT_DIR/rootfs/psl-desktop-rootfs-aarch64.ext4"
for f in "$KERNEL" "$INITRD" "$ROOTFS"; do [ -f "$f" ] || die "缺少 $f"; done
RES="$OUT_DIR/results/$SC"; rm -rf "$RES"; mkdir -p "$RES"
# 帧号标记带的解码器：Stage B 的参考实现（只读）。没有它时检查器退回到按时间范围找
FM_DIR="${FRAME_MARK_DIR:-$PSL_WORK/stageb-qemu/userspace/tools}"; mkdir -p "$CACHE_DIR/empty"; [ -f "$FM_DIR/frame-mark.py" ] || FM_DIR="$CACHE_DIR/empty"
wait_load
if [ "$PSL_BUILD_BACKEND" != docker ]; then
  # Mac 上原生的 QEMU（Homebrew，默认 TCG：和容器里同一套判据；QEMU_ACCEL=hvf 只用来试速度）。容器里 /share 是
  # guest/、rec/、ts/（只读）+ results/ 几个挂载，9p 只能共享一个目录：放前三个的副本，跑完把 results/ 移到 out/results/<场景>
  SHARE="$OUT_DIR/qemu-share/$SC"; rm -rf "$SHARE"; mkdir -p "$SHARE"
  cp -R "$DESK_DIR/tests/guest" "$SHARE/guest"; cp -R "$REC" "$SHARE/rec"; cp -R "$DESK_DIR/tests/shell" "$SHARE/ts"; mkdir "$SHARE/results"
  command -v "${PSL_QEMU:-qemu-system-aarch64}" >/dev/null || die "没有 qemu-system-aarch64（brew install qemu）"
  set +e
  "$HOST_PYTHON" -B "$DESK_DIR/tests/in-container/orchestrate.py" --scenario "$SC" --kernel "$KERNEL" --initrd "$INITRD" \
     --rootfs "$ROOTFS" --share "$SHARE" --qmp "/tmp/psl-desk-$$.sock" --accel "${QEMU_ACCEL:-tcg}" \
     --append "$APPEND" --gpu "$GPU" --mem "$MEM" --timeout "${QEMU_TIMEOUT:-7200}" 2>&1 | tee "$LOG_DIR/qemu-$SC.log"
  qrc=${PIPESTATUS[0]}
  rmdir "$RES"; mv "$SHARE/results" "$RES"; rm -rf "$SHARE"
  KEEP_PPM="${KEEP_PPM:-0}" FRAME_MARK_TOOL="$FM_DIR/frame-mark.py" REC_DIR="$REC" \
    "$HOST_PYTHON" -B "$DESK_DIR/tests/in-container/checks.py" "$SC" "$RES" 2>&1 | tee "$LOG_DIR/check-$SC.log"
  crc=${PIPESTATUS[0]}
  set -e
  [ "$qrc" = 0 ] || log "QEMU 没有正常走完（退出码 ${qrc}）"
  [ "$qrc" = 0 ] && [ "$crc" = 0 ]
  exit
fi
set +e
docker run --rm --name "$NAME_PREFIX-qemu-$SC" --platform "$DOCKER_PLATFORM" \
  -v "$COMP_DIR/out/kernel:/k:ro" -v "$STAGEA_DIR/out/initramfs:/i:ro" -v "$OUT_DIR/rootfs:/r:ro" \
  -v "$DESK_DIR/tests/guest:/share/guest:ro" -v "$RES:/share/results" -v "$REC:/share/rec:ro" -v "$DESK_DIR/tests/shell:/share/ts:ro" \
  -v "$DESK_DIR/tests/in-container:/t:ro" \
  "$TOOLS_IMAGE" python3 -B /t/orchestrate.py --scenario "$SC" --kernel /k/Image --initrd /i/psl-initramfs.cpio.lz4 \
     --rootfs /r/psl-desktop-rootfs-aarch64.ext4 --append "$APPEND" --gpu "$GPU" --mem "$MEM" --timeout "${QEMU_TIMEOUT:-7200}" 2>&1 | tee "$LOG_DIR/qemu-$SC.log"
qrc=${PIPESTATUS[0]}
docker run --rm --name "$NAME_PREFIX-check-$SC" --platform "$DOCKER_PLATFORM" -e KEEP_PPM="${KEEP_PPM:-0}" \
  -v "$RES:/res" -v "$DESK_DIR/tests/in-container:/t:ro" -v "$DESK_DIR/tests/shell:/shell:ro" -v "$FM_DIR:/fm:ro" -v "$REC:/rec:ro" "$TOOLS_IMAGE" python3 -B /t/checks.py "$SC" /res 2>&1 | tee "$LOG_DIR/check-$SC.log"
crc=${PIPESTATUS[0]}
set -e
[ "$qrc" = 0 ] || log "QEMU 没有正常走完（退出码 ${qrc}）"
[ "$qrc" = 0 ] && [ "$crc" = 0 ]
