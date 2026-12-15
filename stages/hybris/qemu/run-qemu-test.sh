#!/usr/bin/env bash
# 在 QEMU（aarch64，TCG）里跑 hybris 的全部客体测试，串口日志写到 logs/qemu-guest.log。
#   qemu/run-qemu-test.sh [--timeout 秒] [客体参数…]
# 客体：stageA 的测试内核（主线 6.12.58，配置对齐原厂 GKI）+ stageA 的 Arch rootfs（只读 + tmpfs 叠加）
#   vda rootfs  vdb android-root.erofs  vdc system_ext.erofs  vdd 原厂 vendor.img  vde 原厂 odm.img
#   9p: hybris（本目录，只读）、results（out/qemu-results，可写）
# 客体参数写进内核命令行的 psl.test=…（逗号分隔：func,scan,container,audit；默认全部）。
# 运行方式 PSL_HYBRIS_RUNNER：
#   builder（默认，不用 Docker）  initramfs 在 Builder VM 的 SDK 根里打（psl builder sdk-run；静态的 busybox 来自阶段 A
#                                的 rootfs），QEMU 是宿主上原生的 qemu-system-aarch64（Homebrew，PSL_QEMU 可换；TCG，参数和
#                                容器里相同），超时用 Homebrew coreutils 的 timeout
#   docker                       原来的工具镜像 psl-hybris-tools:1（docker/Dockerfile.tools）
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../env.sh
source "$HERE/../env.sh"
TIMEOUT=3600
[ "${1:-}" = --timeout ] && { TIMEOUT=$2; shift 2; }
TESTS=${1:-func,tls,audit,scan,container}
KIMG=$PSL_TEST_KERNEL_DIR/Image
VBLK=$(find "$PSL_TEST_KERNEL_DIR/mods" -name 'virtio_blk.ko*' | head -1)
for f in "$KIMG" "$VBLK" "$PSL_ROOTFS_EROFS" "$PSL_IMAGES_DIR/vendor.img" "$PSL_IMAGES_DIR/odm.img" \
         "$OUT_DIR/stock-images/android-root.erofs" "$OUT_DIR/stock-images/system_ext.erofs" "$OUT_DIR/pkg/SHA256SUMS"; do
  [ -e "$f" ] || die "缺少 $f"
done
RUNNER=${PSL_HYBRIS_RUNNER:-builder}
case "$RUNNER" in
  builder)
    QEMU_BIN=${PSL_QEMU:-qemu-system-aarch64}
    command -v "$QEMU_BIN" > /dev/null || die "没有 ${QEMU_BIN}（brew install qemu，或用 PSL_QEMU 指定）"
    TIMEOUT_BIN=$(command -v timeout || command -v gtimeout) || die "没有 timeout（brew install coreutils）" ;;
  docker) ensure_tools_image ;;
  *) die "PSL_HYBRIS_RUNNER=${RUNNER}：只能是 builder 或 docker" ;;
esac
mkdir -p "$OUT_DIR/qemu" "$OUT_DIR/qemu-results"
rm -f "$OUT_DIR/qemu-results"/*
# initramfs：busybox + virtio_blk.ko + /init（两种运行方式同一段脚本；输出写到 /o）
MKINITRD='
  d=$(mktemp -d); mkdir -p $d/bin
  cp "$BUSYBOX" $d/bin/busybox
  case '"$(basename "$VBLK")"' in *.xz) xz -dc /kmod/'"$(basename "$VBLK")"' > $d/virtio_blk.ko ;; *.zst) zstd -dc /kmod/'"$(basename "$VBLK")"' > $d/virtio_blk.ko ;; *) cp /kmod/'"$(basename "$VBLK")"' $d/virtio_blk.ko ;; esac
  install -m755 /hybris/qemu/guest-init $d/init
  (cd $d && find . | LC_ALL=C sort | cpio -o -H newc --quiet | gzip -9n) > /o/initramfs.cpio.gz'
if [ "$RUNNER" = docker ]; then
  toolsrun -v "$(dirname "$VBLK"):/kmod:ro" -v "$OUT_DIR/qemu:/o" -- env BUSYBOX=/bin/busybox bash -euc "$MKINITRD"
else
  # out 挂载：开始是空的，结束后并回 $OUT_DIR/qemu；busybox 是阶段 A rootfs 里静态链接的那个
  python3 "$PSL_WORK/devtools/bin/psl" builder sdk-run --root --no-caches --name psl-hybris-initrd -w / \
    -v "$HYBRIS_DIR/qemu:/hybris/qemu:ro" -v "$(dirname "$VBLK"):/kmod:ro" -v "$OUT_DIR/qemu:/o:out" \
    -- env BUSYBOX=/usr/bin/busybox bash -euc '! command -v file > /dev/null || file -L "$BUSYBOX" | grep -q "statically linked" || { echo "$BUSYBOX 不是静态链接的" >&2; exit 1; }'"$MKINITRD"
fi
LOGF=$LOG_DIR/qemu-guest.log
log "启动 QEMU（测试: ${TESTS}，超时 ${TIMEOUT}s）→ $LOGF"
drive() { printf '%s\n' -drive "if=none,file=$1,format=raw,readonly=on,id=$2" -device "virtio-blk-pci,drive=$2"; }
# qemu_args 内核 initramfs rootfs android-root system_ext vendor odm hybris目录 results目录：两种运行方式相同的 QEMU 参数
qemu_args() {
  printf '%s\n' -M virt,gic-version=3 -cpu max,pauth-impdef=on -smp "${QEMU_SMP:-3}" -m "${QEMU_MEM:-2560}" \
    -kernel "$1" -initrd "$2" \
    -append "console=ttyAMA0 panic=-1 loglevel=4 androidboot.hardware=qcom androidboot.selinux=permissive printk.devkmsg=on psl.test=$TESTS" \
    -nographic -no-reboot -net none
  drive "$3" d0; drive "$4" d1; drive "$5" d2; drive "$6" d3; drive "$7" d4
  printf '%s\n' -virtfs "local,path=$8,mount_tag=hybris,security_model=none,readonly=on" \
    -virtfs "local,path=$9,mount_tag=results,security_model=none"
}
set +e
if [ "$RUNNER" = docker ]; then
  # shellcheck disable=SC2046  # 参数一行一个，路径里没有空白
  docker run --rm --platform "$DOCKER_PLATFORM" --name "psl-hybris-qemu-$$" \
    -v "$HYBRIS_DIR:/hybris:ro" -v "$OUT_DIR/qemu-results:/results" \
    -v "$KIMG:/img/Image:ro" -v "$PSL_ROOTFS_EROFS:/img/rootfs.erofs:ro" \
    -v "$OUT_DIR/stock-images:/img/stock:ro" -v "$PSL_IMAGES_DIR:/img/fw:ro" \
    "$TOOLS_IMAGE" timeout -k 10 "$TIMEOUT" qemu-system-aarch64 \
      $(qemu_args /img/Image /hybris/out/qemu/initramfs.cpio.gz /img/rootfs.erofs /img/stock/android-root.erofs \
          /img/stock/system_ext.erofs /img/fw/vendor.img /img/fw/odm.img /hybris /results) \
      < /dev/null > "$LOGF" 2>&1
else
  ARGS=()
  while IFS= read -r a; do ARGS+=("$a"); done < <(qemu_args "$KIMG" "$OUT_DIR/qemu/initramfs.cpio.gz" "$PSL_ROOTFS_EROFS" \
      "$OUT_DIR/stock-images/android-root.erofs" "$OUT_DIR/stock-images/system_ext.erofs" \
      "$PSL_IMAGES_DIR/vendor.img" "$PSL_IMAGES_DIR/odm.img" "$HYBRIS_DIR" "$OUT_DIR/qemu-results")
  "$TIMEOUT_BIN" -k 10 "$TIMEOUT" "$QEMU_BIN" "${ARGS[@]}" < /dev/null > "$LOGF" 2>&1
fi
rc=$?
set -e
tr -d '\r' < "$LOGF" > "$LOGF.tmp" && mv "$LOGF.tmp" "$LOGF"
cp "$OUT_DIR/qemu-results"/*.tsv "$OUT_DIR/qemu-results"/*.txt "$LOG_DIR/" 2>/dev/null || true
grep -E '^(GUEST-|RESULT |SCAN-SUMMARY|STEP )' "$LOGF" || true
[ $rc = 0 ] || log "QEMU 退出码 ${rc}（124 = 超时）"
grep -q '^GUEST-DONE' "$LOGF" || die "客体没有跑完，见 $LOGF"
