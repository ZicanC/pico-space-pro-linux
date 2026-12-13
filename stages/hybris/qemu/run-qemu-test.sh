#!/usr/bin/env bash
# 在 QEMU（aarch64，TCG）里跑 hybris 的全部客体测试，串口日志写到 logs/qemu-guest.log。
#   qemu/run-qemu-test.sh [--timeout 秒] [客体参数…]
# 客体：stageA 的测试内核（主线 6.12.58，配置对齐原厂 GKI）+ stageA 的 Arch rootfs（只读 + tmpfs 叠加）
#   vda rootfs  vdb android-root.erofs  vdc system_ext.erofs  vdd 原厂 vendor.img  vde 原厂 odm.img
#   9p: hybris（本目录，只读）、results（out/qemu-results，可写）
# 客体参数写进内核命令行的 psl.test=…（逗号分隔：func,scan,container,audit；默认全部）。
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
ensure_tools_image
mkdir -p "$OUT_DIR/qemu" "$OUT_DIR/qemu-results"
rm -f "$OUT_DIR/qemu-results"/*
# initramfs：busybox + virtio_blk.ko + /init
toolsrun -v "$(dirname "$VBLK"):/kmod:ro" -- bash -euc '
  d=$(mktemp -d); mkdir -p $d/bin
  cp /bin/busybox $d/bin/busybox
  case '"$(basename "$VBLK")"' in *.xz) xz -dc /kmod/'"$(basename "$VBLK")"' > $d/virtio_blk.ko ;; *.zst) zstd -dc /kmod/'"$(basename "$VBLK")"' > $d/virtio_blk.ko ;; *) cp /kmod/'"$(basename "$VBLK")"' $d/virtio_blk.ko ;; esac
  install -m755 /hybris/qemu/guest-init $d/init
  (cd $d && find . | LC_ALL=C sort | cpio -o -H newc --quiet | gzip -9n) > /hybris/out/qemu/initramfs.cpio.gz'
LOGF=$LOG_DIR/qemu-guest.log
log "启动 QEMU（测试: ${TESTS}，超时 ${TIMEOUT}s）→ $LOGF"
drive() { printf '%s\n' -drive "if=none,file=$1,format=raw,readonly=on,id=$2" -device "virtio-blk-pci,drive=$2"; }
set +e
docker run --rm --platform "$DOCKER_PLATFORM" --name "psl-hybris-qemu-$$" \
  -v "$HYBRIS_DIR:/hybris:ro" -v "$OUT_DIR/qemu-results:/results" \
  -v "$KIMG:/img/Image:ro" -v "$PSL_ROOTFS_EROFS:/img/rootfs.erofs:ro" \
  -v "$OUT_DIR/stock-images:/img/stock:ro" -v "$PSL_IMAGES_DIR:/img/fw:ro" \
  "$TOOLS_IMAGE" timeout -k 10 "$TIMEOUT" qemu-system-aarch64 \
    -M virt,gic-version=3 -cpu max,pauth-impdef=on -smp "${QEMU_SMP:-3}" -m "${QEMU_MEM:-2560}" \
    -kernel /img/Image -initrd /hybris/out/qemu/initramfs.cpio.gz \
    -append "console=ttyAMA0 panic=-1 loglevel=4 androidboot.hardware=qcom androidboot.selinux=permissive printk.devkmsg=on psl.test=$TESTS" \
    -nographic -no-reboot -net none \
    $(drive /img/rootfs.erofs d0) $(drive /img/stock/android-root.erofs d1) $(drive /img/stock/system_ext.erofs d2) \
    $(drive /img/fw/vendor.img d3) $(drive /img/fw/odm.img d4) \
    -virtfs local,path=/hybris,mount_tag=hybris,security_model=none,readonly=on \
    -virtfs local,path=/results,mount_tag=results,security_model=none \
    < /dev/null > "$LOGF" 2>&1
rc=$?
set -e
tr -d '\r' < "$LOGF" > "$LOGF.tmp" && mv "$LOGF.tmp" "$LOGF"
cp "$OUT_DIR/qemu-results"/*.tsv "$OUT_DIR/qemu-results"/*.txt "$LOG_DIR/" 2>/dev/null || true
grep -E '^(GUEST-|RESULT |SCAN-SUMMARY|STEP )' "$LOGF" || true
[ $rc = 0 ] || log "QEMU 退出码 ${rc}（124 = 超时）"
grep -q '^GUEST-DONE' "$LOGF" || die "客体没有跑完，见 $LOGF"
