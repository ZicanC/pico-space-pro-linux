#!/usr/bin/env bash
# 在 arm64 容器里（没有 QEMU、没有 systemd）用 headless 的 sway 把空间桌面按 QEMU 场景同样的步骤跑一遍并判定。
# 原生速度，几十秒跑完：用来开发和回归。它不是验收用的结果（上屏的是虚拟输出，输入不经过输入设备）。
# 产物：out/results/container/，日志 logs/container.log、logs/check-container.log
# run-container.sh replay：回放场景（container-replay.sh）：头部位姿、注视、手、手柄来自一段录制，按帧推进；
#   还有启动器、虚拟键盘、多个窗口共用一个显示器。产物 out/results/container-replay/，日志 logs/container-replay.log、
#   logs/check-container-replay.log。先跑 tests/make-recordings.sh。
# run-container.sh mr：MR 桌面（container-replay.sh 的 SCENARIO=mr）：链路帧是双倍宽的 7104x3840，psl-spaced 用 Alpha 混合模式，
#   背景透明。产物 out/results/container-mr/，日志 logs/container-mr.log、logs/check-container-mr.log。
source "$(dirname "$0")/../env.sh"
MODE=${1:-session}
# 后端（M5.8）：默认在 Builder VM 的 SDK 根上的一次性 chroot 里跑同一个 container-run.sh（root，没有网络，/dev/shm 2g），
# 检查器在 Mac 上直接跑；PSL_BUILD_BACKEND=docker 时在 psl-sdk 容器里（检查器在 psl-desktop-tools 容器里）。
[ "$PSL_BUILD_BACKEND" != docker ] || docker image inspect psl-sdk:latest >/dev/null 2>&1 || die "没有 psl-sdk:latest"
[ -f "$OUT_DIR/repo/psl-desktop.current" ] || die "先构建包：pkgs/build-pkgs.sh"
[ "$PSL_BUILD_BACKEND" = docker ] && tools_image
case "$MODE" in
  session) NAME=container; EXTRA=() ;;
  replay)
    NAME=container-replay
    [ -f "$OUT_DIR/recordings/desk-drag/replay.bin" ] || die "先生成录制：tests/make-recordings.sh"
    [ -f "$OUT_DIR/repo/psl-desktop-tests.current" ] || die "先构建包：pkgs/build-pkgs.sh"
    ls "$PSL_WORK"/devtools/out/repo/psl/psl-copro-sim-*.pkg.tar.zst >/dev/null 2>&1 || die "缺少 devtools 的 psl-copro-sim 包"
    EXTRA=(-e SESSION=container-replay.sh -v "$PSL_WORK/devtools/out/repo/psl:/repo-sim:ro" -v "$OUT_DIR/recordings:/rec:ro") ;;
  mr)
    NAME=container-mr
    [ -f "$OUT_DIR/recordings/desk-drag/replay.bin" ] || die "先生成录制：tests/make-recordings.sh"
    [ -f "$OUT_DIR/repo/psl-desktop-tests.current" ] || die "先构建包：pkgs/build-pkgs.sh"
    ls "$PSL_WORK"/devtools/out/repo/psl/psl-copro-sim-*.pkg.tar.zst >/dev/null 2>&1 || die "缺少 devtools 的 psl-copro-sim 包"
    EXTRA=(-e SESSION=container-replay.sh -e SCENARIO=mr -v "$PSL_WORK/devtools/out/repo/psl:/repo-sim:ro" -v "$OUT_DIR/recordings:/rec:ro") ;;
  *) die "用法: run-container.sh [session|replay|mr]" ;;
esac
RES="$OUT_DIR/results/$NAME"; rm -rf "$RES"; mkdir -p "$RES"
wait_load
vols=(-v "$DESK_DIR/tests/in-container:/t:ro" -v "$DESK_DIR/rootfs/packages.lock:/lock:ro"
      -v "$CACHE_DIR/pkg:/pkg:ro" -v "$STAGEA_DIR/cache/pkg:/pkg-ro/stagea:ro" -v "$COMP_DIR/cache/pkg:/pkg-ro/compositor:ro" -v "$PSL_WORK/devtools/cache/pkg:/pkg-ro/devtools:ro"
      -v "$OUT_DIR/repo:/repo:ro" -v "$COMP_DIR/out/repo:/repo-comp:ro")
set +e
if [ "$PSL_BUILD_BACKEND" != docker ]; then
  builder_run --root --no-caches --shm 2g --name "desktop-$NAME" ${EXTRA[@]+"${EXTRA[@]}"} "${vols[@]}" -v "$RES:/res:out" \
    -- bash /t/container-run.sh 2>&1 | tee "$LOG_DIR/$NAME.log"
  rrc=${PIPESTATUS[0]}
  KEEP_PPM="${KEEP_PPM:-0}" REC_DIR="$OUT_DIR/recordings" "$HOST_PYTHON" -B "$DESK_DIR/tests/in-container/checks.py" "$NAME" "$RES" 2>&1 \
    | tee "$LOG_DIR/check-$NAME.log"
  crc=${PIPESTATUS[0]}
  set -e
  [ "$rrc" = 0 ] || log "chroot 里的流程没有正常走完（退出码 ${rrc}）"
  [ "$rrc" = 0 ] && [ "$crc" = 0 ]
  exit
fi
docker run --rm --name "$NAME_PREFIX-$NAME" --platform "$DOCKER_PLATFORM" -u root --cap-add SYS_NICE --shm-size 2g ${EXTRA[@]+"${EXTRA[@]}"} "${vols[@]}" \
  -v "$RES:/res" psl-sdk:latest bash /t/container-run.sh 2>&1 | tee "$LOG_DIR/$NAME.log"
rrc=${PIPESTATUS[0]}
docker run --rm --name "$NAME_PREFIX-$NAME-check" --platform "$DOCKER_PLATFORM" -e KEEP_PPM="${KEEP_PPM:-0}" \
  -v "$RES:/res" -v "$DESK_DIR/tests/in-container:/t:ro" -v "$OUT_DIR/recordings:/rec:ro" "$TOOLS_IMAGE" python3 -B /t/checks.py "$NAME" /res 2>&1 | tee "$LOG_DIR/check-$NAME.log"
crc=${PIPESTATUS[0]}
set -e
[ "$rrc" = 0 ] || log "容器里的流程没有正常走完（退出码 ${rrc}）"
[ "$rrc" = 0 ] && [ "$crc" = 0 ]
