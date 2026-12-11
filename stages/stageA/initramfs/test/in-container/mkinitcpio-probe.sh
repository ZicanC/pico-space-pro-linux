#!/bin/bash
# 可行性探针：SteamOS（Steam Frame）用 Arch 的 mkinitcpio + 自定义钩子做 initrd。PSL 阶段 A 能不能照搬？
# 在 PSL rootfs 的可写副本里装上 ALARM 的 mkinitcpio / mkinitcpio-busybox（版本来自锁定的同步数据库），
# 量出关键事实。由 test/probe-mkinitcpio.sh 调用，只读引用原厂 init_boot 的大小。
set -uo pipefail
cp --sparse=always /h/rootfs/psl-rootfs-aarch64.ext4 /tmp/p.ext4
P=/psl; mkdir -p $P; mount -o loop /tmp/p.ext4 $P
mount -t proc proc $P/proc; mount -t sysfs sys $P/sys; mount --rbind /dev $P/dev; mount -t tmpfs t $P/tmp
rm -f $P/etc/resolv.conf; cp /etc/resolv.conf $P/etc/resolv.conf
cp /h/lockdb/*.db $P/var/lib/pacman/sync/
sed '/^\[aur\]/,/^Include/d' $P/etc/pacman.conf > $P/tmp/pc.conf
chroot $P sh -c 'pacman-key --init >/dev/null 2>&1; pacman-key --populate archlinuxarm >/dev/null 2>&1; pacman --config /tmp/pc.conf -S --noconfirm --needed mkinitcpio mkinitcpio-busybox >/tmp/inst.log 2>&1 || tail -5 /tmp/inst.log'
echo "== 版本"; chroot $P pacman -Q mkinitcpio mkinitcpio-busybox
echo "== mkinitcpio 的 busybox 是否静态链接"; chroot $P file /usr/lib/initcpio/busybox | sed 's/, BuildID.*//'
echo "== PSL /init 依赖的 applet 是否存在于 mkinitcpio-busybox"
chroot $P /usr/lib/initcpio/busybox --list > /tmp/al
for a in mdev setsid blockdev telnetd switch_root findfs insmod losetup cttyhack killall; do grep -qx $a /tmp/al && echo "  $a: 有" || echo "  $a: 无"; done
echo "== mkinitcpio /init 挂 devtmpfs（原厂 GKI 没有 CONFIG_DEVTMPFS）"; grep -n "mount -t devtmpfs" $P/usr/lib/initcpio/init_functions
printf 'HOOKS=(base)\n' > $P/tmp/m.conf
echo "== 只有 base 钩子、不含任何内核模块（-k none）时的镜像大小（字节）"
for z in zstd gzip lz4; do
  printf 'HOOKS=(base)\nCOMPRESSION="%s"\n' $z > $P/tmp/m-$z.conf
  [ $z = lz4 ] && echo 'COMPRESSION_OPTIONS=(-l -9)' >> $P/tmp/m-$z.conf
  [ $z = zstd ] && echo 'COMPRESSION_OPTIONS=(-19)' >> $P/tmp/m-$z.conf
  chroot $P env SOURCE_DATE_EPOCH=1764547200 mkinitcpio -k none -c /tmp/m-$z.conf -g /tmp/m-$z.img >/dev/null 2>&1
  echo "  $z: $(stat -c %s $P/tmp/m-$z.img 2>/dev/null || echo 失败) 字节（$(chroot $P lsinitcpio -a /tmp/m-$z.img 2>/dev/null | grep -iE 'compressed with' | sed 's/.*with: //')，解压后 $(chroot $P lsinitcpio -a /tmp/m-$z.img 2>/dev/null | grep -i 'uncompressed size' | sed 's/.*size: //')）"
done
echo "  xz: 不可用（原厂 GKI：# CONFIG_RD_XZ is not set）"
echo "== 镜像里的 lib/bin/sbin 是软链接（vendor_boot ramdisk 先解出真实的 /lib 目录，内核解包器无法用软链接替换非空目录）"
chroot $P sh -c 'lsinitcpio -l /tmp/m-gzip.img 2>/dev/null | grep -E " (lib|bin|sbin) -> " || lsinitcpio /tmp/m-gzip.img | grep -xE "lib|bin|sbin"'
echo "== 可复现：同样参数构建两次"
chroot $P env SOURCE_DATE_EPOCH=1764547200 mkinitcpio -k none -c /tmp/m-gzip.conf -g /tmp/m-gzip2.img >/dev/null 2>&1
sha256sum $P/tmp/m-gzip.img $P/tmp/m-gzip2.img | sed "s#$P##"
STOCK=$(stat -c %s /h/stock-init-boot-ramdisk 2>/dev/null || echo 0)
echo "== init_boot 容量预算"
echo "  分区 8388608 字节；原厂 init_boot ramdisk（lz4）$STOCK 字节；头部 4096 字节 + AVB footer"
echo "  留给 PSL 的空间 < $((8388608 - 4096 - 65536 - STOCK)) 字节；PSL 现在的 ramdisk（静态 busybox + psl-tool + 钩子）约 1.47 MB"
