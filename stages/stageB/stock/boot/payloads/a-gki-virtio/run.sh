#!/bin/sh
# Experiment a payload: do the GKI virtio modules work with QEMU's virtio-pci devices?
echo "== virtio devices (name: device id, driver)"
for d in /sys/bus/virtio/devices/*; do
	[ -e "$d" ] || continue
	drv=-
	[ -L "$d/driver" ] && drv=$(basename "$(readlink "$d/driver")")
	echo "${d##*/}: device=$(cat "$d/device") vendor=$(cat "$d/vendor") features=$(cat "$d/features" | cut -c1-40) driver=$drv"
done

echo "== block devices"
cat /proc/partitions
for b in /sys/block/vd*; do
	[ -e "$b" ] || continue
	echo "${b##*/}: serial=$(cat "$b/serial" 2>/dev/null) size_sectors=$(cat "$b/size") ro=$(cat "$b/ro")"
done
ls -l /dev/vd* 2>&1

# host -> guest: the read-only disk is a tar archive
echo "== read test (/dev/vda is a tar archive made on the host)"
tar -tvf /dev/vda 2>&1
tar -xOf /dev/vda hello.txt 2>&1

# guest -> host: write a tar archive to the second disk
echo "== write test (tar to /dev/vdb, checked on the host afterwards)"
cd /tmp || exit 1
echo "written by the guest, kernel $(uname -r)" > result.txt
cat /proc/modules > modules.txt
tar -cf /dev/vdb result.txt modules.txt 2>&1 && echo "tar to /dev/vdb: ok"
sync

echo "== virtio console"
ls -l /dev/hvc0 /dev/vport* 2>&1
for p in /sys/class/virtio-ports/*; do
	[ -e "$p" ] || continue
	echo "${p##*/}: name=$(cat "$p/name" 2>/dev/null)"
done
echo "hello from the guest via hvc0" > /dev/hvc0 && echo "write to /dev/hvc0: ok"
# only named ports: the port behind hvc0 refuses open() with ENXIO
for p in /sys/class/virtio-ports/*; do
	[ -e "$p" ] || continue
	[ -n "$(cat "$p/name" 2>/dev/null)" ] || continue
	n=/dev/${p##*/}
	echo "hello from the guest via $n" > "$n" && echo "write to $n: ok"
done

echo "== interrupts of the virtio devices"
grep -E 'CPU0|virtio|MSI' /proc/interrupts
exit 0
