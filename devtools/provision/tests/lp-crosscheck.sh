#!/usr/bin/env bash
# psl/lp.py 与 AOSP lpmake/lpdump/lpunpack、stageA 的 psl-tool 交叉验证。
# 用法: provision/tests/lp-crosscheck.sh        日志写 logs/provision/lp-crosscheck.log
# 环境变量:
#   PSL_PROVISION_RUNNER  builder（默认）：Builder VM 的 SDK 根（psl builder sdk-run，不用 Docker；android-tools
#                         来自阶段 A 的 rootfs，SDK 根建在它上面）；docker：原来的 psl-sdk 镜像
#   PSL_LP_IMAGE   docker 时用的镜像（带 android-tools 和 python3 的 aarch64 镜像），默认 psl-sdk:latest（psl sdk build --backend docker）
#   PSL_STAGEA     stageA 目录，默认 devtools 的上一级里的 stageA；其中 out/initramfs/psl-tool 不存在时跳过 psl-tool 的项
# 只读挂载 devtools 的 psl/ 和这个测试的脚本、stageA 的 out/initramfs；所有镜像都在一次性环境的 /tmp 里生成，
# 结束即删除。不接触任何设备。
set -euo pipefail
DEVTOOLS="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
: "${PSL_PROVISION_RUNNER:=builder}"
: "${PSL_LP_IMAGE:=psl-sdk:latest}"
: "${PSL_STAGEA:=$DEVTOOLS/../stageA}"
: "${DOCKER_PLATFORM:=linux/arm64}"
PY=${PSL_PYTHON:-python3}
LOG_DIR="$DEVTOOLS/logs/provision"; mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/lp-crosscheck.log"
INNER=/devtools/provision/tests/in-container/lp-crosscheck-inner.sh
HAVE_PT=0; [ -x "$PSL_STAGEA/out/initramfs/psl-tool" ] && HAVE_PT=1
case "$PSL_PROVISION_RUNNER" in
  builder)
    # 只挂内层脚本要的两样（devtools 在 WORK 之外时 sdk-run 会复制挂载的目录，整个 devtools 太大）
    MOUNTS=(-v "$DEVTOOLS/psl:/devtools/psl:ro" -v "$DEVTOOLS/provision/tests/in-container:/devtools/provision/tests/in-container:ro")
    [ "$HAVE_PT" = 1 ] && MOUNTS+=(-v "$(cd "$PSL_STAGEA/out/initramfs" && pwd -P):/initramfs:ro")
    RUN=("$PY" "$DEVTOOLS/bin/psl" builder sdk-run --no-caches --name lp-crosscheck -w /tmp "${MOUNTS[@]}" -- /bin/bash "$INNER")
    DESC="Builder VM 的 SDK 根"
    ;;
  docker)
    if [ -z "${DOCKER_CONFIG:-}" ]; then      # 只含 {} 的配置，避免 macOS 钥匙串弹窗
      export DOCKER_CONFIG="$DEVTOOLS/cache/dockercfg"
      mkdir -p "$DOCKER_CONFIG"
      [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
    fi
    docker image inspect "$PSL_LP_IMAGE" >/dev/null 2>&1 || { echo "错误: 没有镜像 ${PSL_LP_IMAGE}（先 psl sdk build --backend docker，或用 PSL_LP_IMAGE 指定）" >&2; exit 2; }
    MOUNTS=(-v "$DEVTOOLS:/devtools:ro")
    [ "$HAVE_PT" = 1 ] && MOUNTS+=(-v "$(cd "$PSL_STAGEA/out/initramfs" && pwd -P):/initramfs:ro")
    RUN=(docker run --rm --platform "$DOCKER_PLATFORM" --entrypoint /bin/bash "${MOUNTS[@]}" "$PSL_LP_IMAGE" "$INNER")
    DESC="image=$PSL_LP_IMAGE"
    ;;
  *) echo "错误: PSL_PROVISION_RUNNER=${PSL_PROVISION_RUNNER}：只能是 builder 或 docker" >&2; exit 2 ;;
esac
{
  echo "# lp-crosscheck $(date -u +%Y-%m-%dT%H:%M:%SZ) runner=$PSL_PROVISION_RUNNER $DESC"
  "${RUN[@]}"
} 2>&1 | tee "$LOG"
exit "${PIPESTATUS[0]}"
