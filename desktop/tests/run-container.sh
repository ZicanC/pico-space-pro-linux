#!/usr/bin/env bash
# 在 arm64 容器里（没有 QEMU、没有 systemd）用 headless 的 sway 把空间桌面按 QEMU 场景同样的步骤跑一遍并判定。
# 原生速度，几十秒跑完：用来开发和回归。它不是验收用的结果（上屏的是虚拟输出，输入不经过输入设备）。
# 产物：out/results/container/，日志 logs/container.log、logs/check-container.log
# run-container.sh replay：回放场景（container-replay.sh）：头部位姿、注视、手、手柄来自一段录制，按帧推进；
#   还有启动器、虚拟键盘、多个窗口共用一个显示器。产物 out/results/container-replay/，日志 logs/container-replay.log、
#   logs/check-container-replay.log。先跑 tests/make-recordings.sh。
# run-container.sh mr：MR 桌面（container-replay.sh 的 SCENARIO=mr）：链路帧是双倍宽的 7104x3840，psl-spaced 用 Alpha 混合模式，
#   背景透明。产物 out/results/container-mr/，日志 logs/container-mr.log、logs/check-container-mr.log。
# run-container.sh shell：外壳（container-shell.sh）：主页、程序坞、窗口条、菜单都由录制里的看和捏操作。
#   产物 out/results/container-shell/，日志 logs/container-shell.log、logs/check-container-shell.log。
# run-container.sh around：同样的外壳会话，头显是透视输出（7104x3840），人走开 0.95 米：环境随旋钮张开、走远了露出房间
#   （tests/shell/around.py，边操作边判定）。产物 out/results/container-around/，日志 logs/container-around.log。
# run-container.sh parts：外壳的面板（container-parts.sh）：离线画出每个面板，再用替身驱动装好的 psl-shell。不出图。
#   产物 out/results/container-parts/，日志 logs/container-parts.log。它自己判定，logs/check-container-parts.log 只有它的 RESULT 行。
# run-container.sh layers：运行时画图层画得对不对（container-layers.sh）：四边形、柱面、球面、颜色缩放和规范比，不启动桌面。
#   产物 out/results/container-layers/，日志 logs/container-layers.log，也是自己判定。
# 前三个都是旧规则（PSL_SPACED_SHELL=0），shell 和 around 是外壳模式。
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
  shell)
    NAME=container-shell
    [ -f "$OUT_DIR/recordings/shell-tour/plan.json" ] || die "先生成录制：tests/make-recordings.sh"
    [ -f "$OUT_DIR/repo/psl-desktop-tests.current" ] || die "先构建包：pkgs/build-pkgs.sh"
    ls "$PSL_WORK"/devtools/out/repo/psl/psl-copro-sim-*.pkg.tar.zst >/dev/null 2>&1 || die "缺少 devtools 的 psl-copro-sim 包"
    EXTRA=(-e SESSION=container-shell.sh -v "$PSL_WORK/devtools/out/repo/psl:/repo-sim:ro" -v "$OUT_DIR/recordings:/rec:ro" -v "$DESK_DIR/tests/shell:/ts:ro") ;;
  around)
    NAME=container-around
    [ -f "$OUT_DIR/recordings/walk-away/replay.bin" ] || die "先生成录制：tests/make-recordings.sh"
    [ -f "$OUT_DIR/repo/psl-desktop-tests.current" ] || die "先构建包：pkgs/build-pkgs.sh"
    ls "$PSL_WORK"/devtools/out/repo/psl/psl-copro-sim-*.pkg.tar.zst >/dev/null 2>&1 || die "缺少 devtools 的 psl-copro-sim 包"
    EXTRA=(-e SESSION=container-shell.sh -e SCENARIO=around -v "$PSL_WORK/devtools/out/repo/psl:/repo-sim:ro" -v "$OUT_DIR/recordings:/rec:ro" -v "$DESK_DIR/tests/shell:/ts:ro") ;;
  parts) NAME=container-parts; EXTRA=(-e SESSION=container-parts.sh -v "$DESK_DIR/tests/shell:/ts:ro" -v "$DESK_DIR/src/shell-proto:/src/shell-proto:ro") ;;
  layers) NAME=container-layers; EXTRA=(-e SESSION=container-layers.sh) ;;
  *) die "用法: run-container.sh [session|replay|mr|shell|around|parts|layers]" ;;
esac
RES="$OUT_DIR/results/$NAME"; rm -rf "$RES"; mkdir -p "$RES"
wait_load
vols=(-v "$DESK_DIR/tests/in-container:/t:ro" -v "$DESK_DIR/rootfs/packages.lock:/lock:ro"
      -v "$CACHE_DIR/pkg:/pkg:ro" -v "$STAGEA_DIR/cache/pkg:/pkg-ro/stagea:ro" -v "$COMP_DIR/cache/pkg:/pkg-ro/compositor:ro" -v "$PSL_WORK/devtools/cache/pkg:/pkg-ro/devtools:ro"
      -v "$OUT_DIR/repo:/repo:ro" -v "$COMP_DIR/out/repo:/repo-comp:ro")
own_verdict() { grep '^RESULT' "$LOG_DIR/$NAME.log" > "$LOG_DIR/check-$NAME.log"; exit "$1"; }   # 场景自己判定的，没有截屏要检查器看
set +e
if [ "$PSL_BUILD_BACKEND" != docker ]; then
  builder_run --root --no-caches --shm 2g --name "desktop-$NAME" ${EXTRA[@]+"${EXTRA[@]}"} "${vols[@]}" -v "$RES:/res:out" \
    -- bash /t/container-run.sh 2>&1 | tee "$LOG_DIR/$NAME.log"
  rrc=${PIPESTATUS[0]}
  case "$MODE" in parts|layers|around) own_verdict "$rrc" ;; esac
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
case "$MODE" in parts|layers|around) own_verdict "$rrc" ;; esac
docker run --rm --name "$NAME_PREFIX-$NAME-check" --platform "$DOCKER_PLATFORM" -e KEEP_PPM="${KEEP_PPM:-0}" \
  -v "$RES:/res" -v "$DESK_DIR/tests/in-container:/t:ro" -v "$DESK_DIR/tests/shell:/shell:ro" -v "$OUT_DIR/recordings:/rec:ro" \
  "$TOOLS_IMAGE" python3 -B /t/checks.py "$NAME" /res 2>&1 | tee "$LOG_DIR/check-$NAME.log"
crc=${PIPESTATUS[0]}
set -e
[ "$rrc" = 0 ] || log "容器里的流程没有正常走完（退出码 ${rrc}）"
[ "$rrc" = 0 ] && [ "$crc" = 0 ]
