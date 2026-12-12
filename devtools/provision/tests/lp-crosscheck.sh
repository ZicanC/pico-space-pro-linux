#!/usr/bin/env bash
# psl/lp.py 与 AOSP lpmake/lpdump/lpunpack、stageA 的 psl-tool 交叉验证（需要 docker）。
# 用法: provision/tests/lp-crosscheck.sh        日志写 logs/provision/lp-crosscheck.log
# 环境变量:
#   PSL_LP_IMAGE   带 android-tools（lpmake/lpdump/lpunpack）和 python3 的 aarch64 镜像，默认 psl-sdk:latest（psl sdk build 生成）
#   PSL_STAGEA     stageA 目录，默认 devtools 的上一级里的 stageA；其中 out/initramfs/psl-tool 不存在时跳过 psl-tool 的项
# 只读挂载 devtools 和 stageA 的 out/initramfs；所有镜像都在容器的 /tmp 里生成，容器退出即删除。不接触任何设备。
set -euo pipefail
DEVTOOLS="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
: "${PSL_LP_IMAGE:=psl-sdk:latest}"
: "${PSL_STAGEA:=$DEVTOOLS/../stageA}"
: "${DOCKER_PLATFORM:=linux/arm64}"
if [ -z "${DOCKER_CONFIG:-}" ]; then      # 只含 {} 的配置，避免 macOS 钥匙串弹窗
  export DOCKER_CONFIG="$DEVTOOLS/cache/dockercfg"
  mkdir -p "$DOCKER_CONFIG"
  [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
fi
docker image inspect "$PSL_LP_IMAGE" >/dev/null 2>&1 || { echo "错误: 没有镜像 ${PSL_LP_IMAGE}（先 psl sdk build，或用 PSL_LP_IMAGE 指定）" >&2; exit 2; }
LOG_DIR="$DEVTOOLS/logs/provision"; mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/lp-crosscheck.log"
MOUNTS=(-v "$DEVTOOLS:/devtools:ro")
if [ -x "$PSL_STAGEA/out/initramfs/psl-tool" ]; then
  MOUNTS+=(-v "$(cd "$PSL_STAGEA/out/initramfs" && pwd -P):/initramfs:ro")
fi
{
  echo "# lp-crosscheck $(date -u +%Y-%m-%dT%H:%M:%SZ) image=$PSL_LP_IMAGE"
  docker run --rm --platform "$DOCKER_PLATFORM" --entrypoint /bin/bash "${MOUNTS[@]}" "$PSL_LP_IMAGE" \
    /devtools/provision/tests/in-container/lp-crosscheck-inner.sh
} 2>&1 | tee "$LOG"
exit "${PIPESTATUS[0]}"
