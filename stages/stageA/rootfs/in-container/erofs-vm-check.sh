#!/bin/sh
# 设备虚拟机里跑的两项（M5.8，Builder VM 后端）：由 erofs-vm-pack.sh 放进 ctl 盘（run.sh），busybox sh 执行。
# 判据和 verify.sh 里的原样相同：同一个 updtest（在被测 rootfs 的可写副本里 chroot 运行），同一条 find | sort -z | xargs
# sha256sum 再和构建时的 tree.sha256 比较；不同的只是 erofs 由阶段 A 测试内核里的 EROFS 驱动挂载（Docker 里是 Docker Desktop 的内核）。
#   vda = 被测的 ext4（QEMU snapshot=on：写入不落到镜像上）  vdb = 被测的 erofs（只读）  vdc = 本盘（/c）
M=/r; P=0; F=0
res() { if [ "$1" = 0 ]; then echo "PASS: $2"; P=$((P+1)); else echo "FAIL: $2"; F=$((F+1)); fi; }
mount -t ext4 /dev/vda $M || { echo "FAIL: 挂不上被测的 ext4（vda）"; exit 1; }
mount -t proc proc $M/proc; mount -t sysfs sys $M/sys; mount -o rbind /dev $M/dev; mount -t tmpfs t $M/run; mount -t tmpfs t $M/tmp
cp /c/updtest $M/tmp/updtest; chmod 755 $M/tmp/updtest
out=$(chroot $M /tmp/updtest 2>&1); rc=$?
res $rc "$(cat /c/desc-updtest)"; [ $rc = 0 ] || echo "$out" | tail -5 | sed 's/^/    /'
mkdir -p $M/run/e
if mount -t erofs -o ro /dev/vdb /e && mount -o bind /e $M/run/e; then
  chroot $M /bin/bash -c 'cd /run/e && find . -xdev -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum' > $M/tmp/erofs.sha256
  cp /c/tree.sha256 $M/tmp/tree.sha256
  n=$(wc -l < $M/tmp/erofs.sha256)
  out=$(chroot $M diff -q /tmp/erofs.sha256 /tmp/tree.sha256 2>&1); rc=$?
  res $rc "$(sed "s/@N@/$n/" /c/desc-erofs)"; [ $rc = 0 ] || echo "$out" | tail -5 | sed 's/^/    /'
  umount $M/run/e; umount /e
else
  res 1 "$(sed "s/@N@/?/" /c/desc-erofs)"; echo "    测试内核挂不上 erofs（vdb）"
fi
umount -l $M/dev; umount $M/proc $M/sys $M/run $M/tmp; umount $M
echo "== 设备虚拟机（阶段 A 测试内核 $(uname -r)，EROFS 在内核里）: PASS=$P FAIL=$F"
