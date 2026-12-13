#!/bin/bash
# 设备虚拟机的启动包（M5.8，Builder VM 后端）：verify.sh 在 PSL_VERIFY_EROFS_DIR 模式下调用，不要直接运行。
#   erofs-vm-pack.sh <目录> <rootfs 挂载点 $M> <测试内核输出目录> [run.sh]
# 输入：<目录>/ctl/{updtest,desc-updtest,desc-erofs,tree.sha256}（verify.sh 写的）。给了 run.sh 时（psl-tool-test 的
# veritymap 设备测试，见 initramfs/test/in-container/verity-vm-check.sh）用它代替 erofs-vm-check.sh，ctl/ 里放什么由调用者定。输出：
#   <目录>/initrd.cpio   不压缩的 newc：rootfs 自己的静态 busybox、测试内核的 virtio_blk.ko（测试内核里它是模块）、/init
#   <目录>/ctl.img       ext4（卷标 pslverify）：上面的 ctl/ 加上 erofs-vm-check.sh（作为 run.sh）
# 宿主用 env.sh 的 devvm 以阶段 A 的测试内核启动它，ctl.img 总是最后一块盘。verify-rootfs.sh：vda = 被测的 ext4（QEMU
# snapshot=on，相当于容器里的可写副本），vdb = 被测的 erofs（只读），vdc = ctl.img。
set -euo pipefail
D=$1 M=$2 K=$3 RUN=${4:-}
rel=$(cat "$K/kernelrelease")
ko=$K/mods/lib/modules/$rel/kernel/drivers/block/virtio_blk.ko
[ -f "$ko" ] || { echo "没有 $ko（先构建测试内核）"; exit 1; }
[ -n "$RUN" ] || for f in updtest desc-updtest desc-erofs tree.sha256; do [ -s "$D/ctl/$f" ] || { echo "缺少 $D/ctl/$f"; exit 1; }; done
I=$(mktemp -d); trap 'rm -rf "$I"' EXIT
mkdir -p "$I/bin" "$I/proc" "$I/sys" "$I/dev" "$I/c" "$I/r" "$I/e" "$I/tmp"
cp "$M/usr/bin/busybox" "$I/bin/busybox"
"$I/bin/busybox" true 2>/dev/null && ! grep -aq '/lib/ld-linux' "$I/bin/busybox" ||
  { echo "rootfs 里的 busybox 不是静态链接的"; exit 1; }
cp "$ko" "$I/virtio_blk.ko"
cat > "$I/init" <<'INIT'
#!/bin/busybox sh
# 测试内核没有 devtmpfs：/dev 用 tmpfs + mdev（和 PSL initramfs 一样）
/bin/busybox --install -s /bin
export PATH=/bin
mount -t proc proc /proc; mount -t sysfs sys /sys; mount -t tmpfs -o mode=755 dev /dev
mdev -s; insmod /virtio_blk.ko; sleep 1; mdev -s
# 和 PSL initramfs 的 psl_devfs 钩子一样补上 devpts、shm 和 /dev/fd 一组链接（bash 的 <(...) 要 /dev/fd；Docker 的 /dev 里本来就有）
mkdir -p /dev/pts /dev/shm; mount -t devpts -o gid=5,mode=620,ptmxmode=000 devpts /dev/pts
ln -sf /proc/self/fd /dev/fd; ln -sf fd/0 /dev/stdin; ln -sf fd/1 /dev/stdout; ln -sf fd/2 /dev/stderr
echo "PSL-EROFSVM start kernel=$(uname -r)"
for c in /dev/vd?; do :; done   # ctl 盘总是最后一块
if mount -t ext4 -o ro "$c" /c && [ -f /c/run.sh ]; then sh /c/run.sh; else echo "FAIL: 设备虚拟机里找不到 ctl 盘（$c）"; fi
echo "PSL-EROFSVM end"
poweroff -f
INIT
chmod 755 "$I/init"
(cd "$I" && find . -mindepth 1 | sed 's|^\./||' | LC_ALL=C sort | bsdtar --format=newc --uid 0 --gid 0 -cf - -T -) > "$D/initrd.cpio"
cp "${RUN:-/src/in-container/erofs-vm-check.sh}" "$D/ctl/run.sh"
rm -f "$D/ctl.img"
mke2fs -q -F -t ext4 -L pslverify -d "$D/ctl" "$D/ctl.img" $(( $(du -sm "$D/ctl" | cut -f1) + 16 ))M
echo "erofs-vm-pack: initrd $(stat -c %s "$D/initrd.cpio") 字节（内核 $rel），ctl.img $(stat -c %s "$D/ctl.img") 字节"
