#!/usr/bin/env bash
# 编译合成器验证用的 QEMU 测试内核（约 15–25 分钟，-j$JOBS）。产物：out/kernel/{Image,config,config-diff-vs-stageA.txt}
source "$(dirname "$0")/../env.sh"
tools_image
mkdir -p "$OUT_DIR/kernel"
docker volume create "$KBUILD_VOLUME" >/dev/null
wait_load
docker run --rm --platform "$DOCKER_PLATFORM" -e JOBS="$JOBS" \
  -v "$COMP_DIR/kernel:/src:ro" -v "$STAGEA_DIR/kernel-test:/stagea:ro" -v "$STAGEA_DIR/cache/kernel:/tar:ro" \
  -v "$STAGEA_DIR/out/test-kernel:/stageaout:ro" -v "$KBUILD_VOLUME:/build" -v "$OUT_DIR/kernel:/out" \
  "$TOOLS_IMAGE" bash /src/in-container-build.sh 2>&1 | tee "$LOG_DIR/kernel-build.full.log"
