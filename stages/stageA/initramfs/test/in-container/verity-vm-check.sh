# 设备虚拟机里跑的 veritymap 设备测试（M5.8，Builder VM 后端）：psl-tool-test.sh 把它交给 rootfs/in-container/erofs-vm-pack.sh
# shellcheck shell=sh
# 作为 run.sh 放进 ctl 盘，busybox sh 执行。判据和说明文字就是 verity-dev-tests.sh 本身（和 Docker/QEMU T27 同一份），
# 在被测 rootfs 的可写副本里 chroot 运行，psl-tool 和 v.erofs/v.env 是容器部分刚生成的那一份。
#   vda = 被测的 ext4（QEMU snapshot=on：写入不落到镜像上）  vdb = 本盘（/c）
M=/r
mount -t ext4 /dev/vda $M || { echo "FAIL: 挂不上被测的 ext4（vda）"; exit 1; }
mount -t proc proc $M/proc; mount -t sysfs sys $M/sys; mount -o rbind /dev $M/dev; mount -t tmpfs t $M/run; mount -t tmpfs t $M/tmp
# 测试内核没有 devtmpfs：/dev 是 initrd 的 tmpfs（mdev -s 建好了 loop0..7 和 device-mapper，rbind 进了 chroot）；
# dm 设备节点 /dev/mapper/<名字> 由 psl-tool / libdevmapper 自己建（DM_DISABLE_UDEV=1），和 PSL initramfs 里一样
mkdir -p $M/tmp/vdt; cp /c/v.erofs /c/v.env /c/psl-tool /c/verity-dev-tests.sh $M/tmp/vdt/
chmod 755 $M/tmp/vdt/psl-tool $M/tmp/vdt/verity-dev-tests.sh
chroot $M /tmp/vdt/verity-dev-tests.sh /tmp/vdt/psl-tool /tmp/vdt 2>&1
echo "PSL-VDT rc=$?"
umount -l $M/dev $M/proc $M/sys $M/run $M/tmp $M   # snapshot=on，不落盘；-l 免得 loop 释放慢时报 busy
