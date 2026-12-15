# shellcheck shell=bash
# 阶段 B（QEMU 仿真）脚本的公共环境。被 qemu/、stock/、kernel/、drivers/、difftest/ 下的脚本 source。
set -euo pipefail

STAGEB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# 原厂提取物的位置：只在构建/运行时按路径引用，绝不复制进可分发的目录
: "${PSL_FW_VERSION:=6.3.1-b19307}"
: "${PSL_WORK:=$(cd "$STAGEB_DIR/.." && pwd)}"
: "${PSL_BOOT_DIR:=$PSL_WORK/$PSL_FW_VERSION/boot}"          # 解包后的 boot/init_boot/vendor_boot（boot/kernel = 原厂 GKI Image）
: "${PSL_IMAGES_DIR:=$PSL_WORK/$PSL_FW_VERSION/images}"
: "${PSL_DT_DIR:=$PSL_WORK/$PSL_FW_VERSION/dt}"
: "${PSL_FS_DIR:=/Volumes/psl-casefs/$PSL_FW_VERSION/fs}"    # vendor_dlkm、system_dlkm 等
: "${PSL_KERNEL_TARBALL:=$PSL_WORK/stageA/cache/kernel/linux-6.12.58.tar.xz}"   # 复用阶段 A 已下载并验签的主线源码
: "${PSL_KERNEL_TARSIGN:=$PSL_WORK/stageA/cache/kernel/linux-6.12.58.tar.sign}"

: "${CACHE_DIR:=$STAGEB_DIR/cache}"     # 下载物（QEMU / ACK 源码包）
: "${OUT_DIR:=$STAGEB_DIR/out}"         # 构建产物（可能含由原厂文件生成的内容：不分发）
: "${LOG_DIR:=$STAGEB_DIR/logs}"        # 作为证据保留的文本日志
mkdir -p "$CACHE_DIR" "$OUT_DIR" "$LOG_DIR"

# docker：用只含 {} 的 config.json，避免 macOS 钥匙串弹窗
if [ -z "${DOCKER_CONFIG:-}" ]; then
  export DOCKER_CONFIG="$CACHE_DIR/dockercfg"
  mkdir -p "$DOCKER_CONFIG"
  [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
fi
: "${DOCKER_PLATFORM:=linux/arm64}"
: "${BASE_IMAGE:=psl-stageb-base:1}"    # docker/Dockerfile.base
: "${JOBS:=4}"                          # Docker VM 只有 10 核 / 7.75 GiB，且与其他会话共用（用 bash 而不是 zsh source 本文件）

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
die() { log "错误: $*"; exit 1; }

# Docker（M5.8，2026-12-14 起本地默认不用）：阶段 B 里在宿主上直接调用 docker 的地方（drun、ensure_base_image、各脚本里的
# docker volume / run …）都属于 M5.8 之前按容器和 Docker 卷做的研究和旧脚本。只有明确选了 Docker 才运行：
# PSL_STAGEB_RUNNER=docker（或 PSL_BUILD_BACKEND=docker，构建脚本原来的 Docker 分支）；否则打印不用 Docker 的对应，退出码 2。
# CI（.github/scripts/stageb-ci.sh）设 PSL_STAGEB_RUNNER=docker。Builder VM 里 builder-env.sh 换掉 docker() 和 drun，不受影响。
# 提示写到 fd 19（source 时的 stderr）：调用处把 docker 的输出重定向到 /dev/null 时也看得到。
exec 19>&2
stageb_docker_ok() { [ "${PSL_STAGEB_RUNNER:-}" = docker ] || [ "${PSL_BUILD_BACKEND:-}" = docker ]; }
# stageb_docker_gate [这个脚本自己的、不用 Docker 的对应…]：没选 Docker 时打印对应并退出（脚本开头调用）
# shellcheck disable=SC2120  # 参数由调用它的脚本给，env.sh 自己（docker()）不给
stageb_docker_gate() {
  stageb_docker_ok && return 0
  {
    echo "${0##*/}：这一步要 Docker（psl-stageb-base 容器或 Docker 卷），本地默认不再运行（M5.8，2026-12-14 起）。"
    if [ $# -gt 0 ]; then echo "这个脚本不用 Docker 的对应："; printf '  %s\n' "$@"; fi
    echo "阶段 B 不用 Docker 的做法（在构建副本 WORK 里）："
    echo "  QEMU + vivian-ep 设备模型：python3 stageb-qemu/qemu/build-qemu-macos.py（原生构建，代替 qemu/build-qemu.sh 和 Docker 卷）"
    echo "  设备模型 qtest：python3 stageb-qemu/qemu/test/run-native.py（代替 qemu/test/run-all.sh、直接运行 qtest-*.py）"
    echo "  内核、驱动、导出：tools/workspace.py psl build system（Builder VM；scripts/b10k-build.sh 默认也走它）"
    echo "  带 Vivian 模型的设备：tools/workspace.py psl simtest --backend vivian-qemu（psl emu start --backend vivian-qemu）"
    echo "原厂内核、原厂 DT、ACK 模块的研究（stock/、P0/P3 的原厂内核运行）没有不用 Docker 的版本；只经 drun 的其他旧脚本"
    echo "（主机单测 svc-unit、userspace/ 和 initramfs/ 下的旧构建与测试、qemu/test 的 smoke / mechanism 测试等）也没有。"
    echo "仍要原来的 Docker 版：PSL_STAGEB_RUNNER=docker bash ${0#"$STAGEB_DIR"/} …"
  } >&19
  exit 2
}
docker() { stageb_docker_gate; command docker "$@"; }

# 构建公共镜像（幂等）
ensure_base_image() {
  docker image inspect "$BASE_IMAGE" >/dev/null 2>&1 && return 0
  log "构建 $BASE_IMAGE"
  docker build --platform "$DOCKER_PLATFORM" -t "$BASE_IMAGE" -f "$STAGEB_DIR/docker/Dockerfile.base" "$STAGEB_DIR/docker"
}

# drun [docker run 额外参数…] -- 命令…   在公共镜像里运行；stageb-qemu 挂在 /stageb，原厂提取物只读挂载
drun() {
  local extra=()
  while [ $# -gt 0 ] && [ "$1" != "--" ]; do extra+=("$1"); shift; done
  [ "${1:-}" = "--" ] && shift
  docker run --rm --platform "$DOCKER_PLATFORM" \
    -v "$STAGEB_DIR:/stageb" \
    -v "$PSL_WORK/$PSL_FW_VERSION:/fw:ro" \
    -v "$PSL_FS_DIR:/fwfs:ro" \
    -v "$PSL_WORK/re:/re:ro" \
    -v "$(dirname "$PSL_KERNEL_TARBALL"):/kcache:ro" \
    -e JOBS="$JOBS" \
    ${extra[@]+"${extra[@]}"} "$BASE_IMAGE" "$@"
}
