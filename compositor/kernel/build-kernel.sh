#!/usr/bin/env bash
# 编译合成器验证用的 QEMU 测试内核（约 15–25 分钟，-j$JOBS）。产物：out/kernel/{Image,config,config-diff-vs-stageA.txt}
# 后端：PSL_BUILD_BACKEND=builder（默认，M5.8）在 Builder VM 里编（kernel/builder-job.sh，虚拟机自己的 GCC），
# =docker 用 psl-compositor-tools 容器。两条路径用同一个 in-container-build.sh，产物都在 out/kernel/。
source "$(dirname "$0")/../env.sh"
mkdir -p "$OUT_DIR/kernel"
if [ "${PSL_BUILD_BACKEND:-builder}" = builder ]; then
  (cd "$PSL_WORK/devtools" && PSL_WORK="$PSL_WORK" python3 bin/psl builder job --start --name compositor-kernel \
     --collect "${OUT_DIR#"$PSL_WORK"/}/kernel" compositor/kernel/builder-job.sh) 2>&1 | tee "$LOG_DIR/kernel-build.full.log"
  exit "${PIPESTATUS[0]}"
fi
tools_image
docker volume create "$KBUILD_VOLUME" >/dev/null
wait_load
docker run --rm --platform "$DOCKER_PLATFORM" -e JOBS="$JOBS" \
  -v "$COMP_DIR/kernel:/src:ro" -v "$STAGEA_DIR/kernel-test:/stagea:ro" -v "$STAGEA_DIR/cache/kernel:/tar:ro" \
  -v "$STAGEA_DIR/out/test-kernel:/stageaout:ro" -v "$KBUILD_VOLUME:/build" -v "$OUT_DIR/kernel:/out" \
  "$TOOLS_IMAGE" bash /src/in-container-build.sh 2>&1 | tee "$LOG_DIR/kernel-build.full.log"
