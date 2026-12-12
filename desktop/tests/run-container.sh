#!/usr/bin/env bash
# 在 arm64 容器里（没有 QEMU、没有 systemd）用 headless 的 sway 把空间桌面按 QEMU 场景同样的步骤跑一遍并判定。
# 原生速度，几十秒跑完：用来开发和回归。它不是验收用的结果（上屏的是虚拟输出，输入不经过输入设备）。
# 产物：out/results/container/，日志 logs/container.log、logs/check-container.log
source "$(dirname "$0")/../env.sh"
docker image inspect psl-sdk:latest >/dev/null 2>&1 || die "没有 psl-sdk:latest"
[ -f "$OUT_DIR/repo/psl-desktop.current" ] || die "先构建包：pkgs/build-pkgs.sh"
tools_image
RES="$OUT_DIR/results/container"; rm -rf "$RES"; mkdir -p "$RES"
wait_load
set +e
docker run --rm --name "$NAME_PREFIX-container" --platform "$DOCKER_PLATFORM" -u root --cap-add SYS_NICE --shm-size 2g \
  -v "$DESK_DIR/tests/in-container:/t:ro" -v "$DESK_DIR/rootfs/packages.lock:/lock:ro" \
  -v "$CACHE_DIR/pkg:/pkg:ro" -v "$STAGEA_DIR/cache/pkg:/pkg-ro/stagea:ro" -v "$COMP_DIR/cache/pkg:/pkg-ro/compositor:ro" -v "$PSL_WORK/devtools/cache/pkg:/pkg-ro/devtools:ro" \
  -v "$OUT_DIR/repo:/repo:ro" -v "$COMP_DIR/out/repo:/repo-comp:ro" -v "$RES:/res" \
  psl-sdk:latest bash /t/container-run.sh 2>&1 | tee "$LOG_DIR/container.log"
rrc=${PIPESTATUS[0]}
docker run --rm --name "$NAME_PREFIX-container-check" --platform "$DOCKER_PLATFORM" -e KEEP_PPM="${KEEP_PPM:-0}" \
  -v "$RES:/res" -v "$DESK_DIR/tests/in-container:/t:ro" "$TOOLS_IMAGE" python3 -B /t/checks.py container /res 2>&1 | tee "$LOG_DIR/check-container.log"
crc=${PIPESTATUS[0]}
set -e
[ "$rrc" = 0 ] || log "容器里的流程没有正常走完（退出码 ${rrc}）"
[ "$rrc" = 0 ] && [ "$crc" = 0 ]
