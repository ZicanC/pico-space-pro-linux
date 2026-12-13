# shellcheck shell=bash
# 阶段 A 构建脚本的公共环境。被 rootfs/、initramfs/、kernel-test/ 下的脚本 source。
set -euo pipefail

# pwd -P：解析成真实路径（工作目录可能经软链接访问；docker 的 bind mount 用真实路径）
STAGEA_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
# 原厂提取物的位置（只在构建时引用，绝不复制进 git 仓库）
: "${PSL_FW_VERSION:=6.3.1-b19307}"
: "${PSL_WORK:=$(cd "$STAGEA_DIR/.." && pwd -P)}"
: "${PSL_BOOT_DIR:=$PSL_WORK/$PSL_FW_VERSION/boot}"          # 解包后的 boot/init_boot/vendor_boot
: "${PSL_IMAGES_DIR:=$PSL_WORK/$PSL_FW_VERSION/images}"
: "${PSL_FS_DIR:=/Volumes/psl-casefs/$PSL_FW_VERSION/fs}"    # vendor_dlkm、system_dlkm 等
: "${PSL_TOOLS:=$PSL_WORK/tools}"                            # AOSP mkbootimg / avbtool

: "${CACHE_DIR:=$STAGEA_DIR/cache}"
: "${OUT_DIR:=$STAGEA_DIR/out}"
: "${LOG_DIR:=$STAGEA_DIR/logs}"
mkdir -p "$CACHE_DIR" "$OUT_DIR" "$LOG_DIR"

# docker：用只含 {} 的 config.json，避免 macOS 钥匙串弹窗
if [ -z "${DOCKER_CONFIG:-}" ]; then
  export DOCKER_CONFIG="$CACHE_DIR/dockercfg"
  mkdir -p "$DOCKER_CONFIG"
  [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
fi
DOCKER=(docker)
: "${DEBIAN_IMAGE:=debian:bookworm}"
: "${DOCKER_PLATFORM:=linux/arm64}"

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
# 构建后端（M5.8）：builder = Builder VM（Mac 上原生 QEMU 里的 Arch Linux ARM 构建机，默认），docker = 原来的 Docker 路径。
# 两条路径用同一份 in-container 脚本、同样的判据，产物放在同一个位置。
: "${PSL_BUILD_BACKEND:=builder}"
case "$PSL_BUILD_BACKEND" in builder|docker) ;; *) echo "PSL_BUILD_BACKEND 只能是 builder 或 docker" >&2; exit 2;; esac
# vjob [--collect WORK 下的目录] [--name 作业名] 参数…：在 Builder VM 里运行 builder/job.sh 参数…（psl builder job --start：
# 虚拟机没运行就先启动、用完关机；已经在运行就直接用）。PSL_BUILDER_DIR 选虚拟机实例（默认 WORK/builder）
vjob() {
  local o=()
  while [ $# -gt 0 ]; do case "$1" in --collect|--name) o+=("$1" "$2"); shift 2;; *) break;; esac; done
  (cd "$PSL_WORK/devtools" && PSL_WORK="$PSL_WORK" python3 bin/psl builder job --start ${o[@]+"${o[@]}"} stageA/builder/job.sh "$@")
}
# vfetch 作业名 目标目录：把作业输出（psl builder job 的 ${PSL_OUT}，宿主上是 <PSL_BUILDER_DIR>/out/jobs/<作业名>/）拷到目标，
# 和 --collect 一样按顶层项替换，但用 APFS 克隆（cp -c）：稀疏的磁盘镜像保持稀疏。--collect 用 Python 的 shutil.copy2，
# 在 macOS 上会把稀疏文件写成实打实的大小（4 GiB 的 rootfs 镜像、QEMU 素材里的整盘镜像），所以大镜像的作业用这个
vfetch() {
  local src="${PSL_BUILDER_DIR:-$PSL_WORK/builder}/out/jobs/$1" dst=$2 item
  [ -d "$src" ] || { echo "没有作业输出 $src" >&2; return 1; }
  mkdir -p "$dst"
  # 同一卷上直接移走：结果只留一份（以前克隆，out/jobs/ 里的原件一直占空间，删掉取回的目录也腾不出来）
  local same=0
  [ "$(stat -f %d "$src" 2>/dev/null || stat -c %d "$src")" = "$(stat -f %d "$dst" 2>/dev/null || stat -c %d "$dst")" ] && same=1
  for item in "$src"/* "$src"/.[!.]*; do
    [ -e "$item" ] || [ -L "$item" ] || continue
    rm -rf "${dst:?}/${item##*/}"
    if [ "$same" = 1 ] && mv "$item" "$dst/"; then continue; fi
    cp -cRp "$item" "$dst/" 2>/dev/null || cp -Rp "$item" "$dst/"
  done
}
# wrel 路径：WORK 下的路径 -> 相对 WORK 的路径（Builder VM 里在 /psl/src/ 下）
wrel() { case "$1" in "$PSL_WORK"/*) echo "${1#"$PSL_WORK"/}";; *) echo "不在 WORK（${PSL_WORK}）里：$1" >&2; return 1;; esac; }
# devvm 日志 启动包目录 镜像[:ro|:snap]…：设备虚拟机（Builder VM 后端里要用 EROFS 的检查；Builder VM 的内核没有 EROFS）。
# 阶段 A 的测试内核（out/test-kernel）+ rootfs/in-container/erofs-vm-pack.sh 打的 initrd.cpio，Mac 上的原生 QEMU
# （PSL_QEMU_ACCEL，默认 hvf）。镜像按顺序成为 vda、vdb…（:ro 只读，:snap 是 QEMU snapshot=on：写入不落到镜像上），
# 启动包里的 ctl.img 是最后一块盘。串口输出（去掉 \r）写进日志，结果由调用者从日志里读
devvm() {
  local log=$1 pk=$2 i=0 spec o d; shift 2
  local -a mach drv=()
  for d in /opt/homebrew/opt/coreutils/libexec/gnubin /usr/local/opt/coreutils/libexec/gnubin; do [ -d $d ] && PATH=$d:$PATH; done
  case "${PSL_QEMU_ACCEL:-hvf}" in hvf) mach=(-M "virt,gic-version=3" -cpu host -accel hvf) ;; *) mach=(-M virt -cpu max -accel "tcg,thread=multi") ;; esac
  for spec in "$@" "$pk/ctl.img:ro"; do
    case "$spec" in *:snap) o=snapshot=on ;; *) o=readonly=on ;; esac
    drv+=(-drive "file=${spec%:*},format=raw,if=none,$o,id=d$i" -device "virtio-blk-pci,drive=d$i,romfile="); i=$((i + 1))
  done
  echo "== 设备虚拟机：$(head -1 "$OUT_DIR/test-kernel/kernelrelease") 测试内核，QEMU $(qemu-system-aarch64 --version | head -1 | awk '{print $4}')（${PSL_QEMU_ACCEL:-hvf}）"
  timeout 900 qemu-system-aarch64 "${mach[@]}" -smp 4 -m 2048 -display none -serial stdio -monitor none -nic none -no-reboot \
    -kernel "$OUT_DIR/test-kernel/Image" -initrd "$pk/initrd.cpio" -append "console=ttyAMA0 panic=-1" "${drv[@]}" \
    < /dev/null 2>&1 | tr -d '\r' > "$log" || true
}

die() { log "错误: $*"; exit 1; }

sha256_of() { if command -v sha256sum >/dev/null; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi; }
