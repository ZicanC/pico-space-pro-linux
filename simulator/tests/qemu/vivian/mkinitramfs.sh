#!/bin/sh
# In the psl-sim-tools container: /mod = <export>/lib/modules/<release> (read-only), /lists/modules-b8.list,
# /t = tests/qemu → /out/initramfs.cpio.gz
set -eu
S=/tmp/stage; rm -rf $S; mkdir -p $S/bin $S/dev $S/proc $S/sys $S/modules $S/root
cp /usr/bin/busybox $S/bin/busybox
for a in sh mount insmod ls grep tr sleep cat mkdir chroot sync poweroff uname echo; do ln -s busybox $S/bin/$a; done
cp /t/vivian/init $S/init; chmod 755 $S/init
{ echo virtio_blk; grep -v '^#' /lists/modules-b8.list; } > $S/modules/list
while read -r m; do
  f=/mod/extra/$m.ko; [ -f "$f" ] || f=/mod/kernel/$m.ko
  cp "$f" $S/modules/
done < $S/modules/list
(cd $S && find . | sort | cpio -o -H newc --owner 0:0 2>/dev/null | gzip -n) > /out/initramfs.cpio.gz
echo "initramfs: $(wc -c < /out/initramfs.cpio.gz) bytes, $(wc -l < $S/modules/list) modules"
