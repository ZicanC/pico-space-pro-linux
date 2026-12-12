#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
#
# Extra payload of scripts/b10k-run-emu.sh, run after the default bring-up payload: it exercises
# the facilities the "emu" kernel variant adds for the devtools emulator guest, inside stage B's
# own busybox initramfs (no Arch guest, no systemd, no udev). Every line starts with "b10k: ".
say() { echo "b10k: $*"; }
ok()  { [ "$1" = 0 ] && echo PASS || echo FAIL; }

say "kernel $(uname -r)"
say "filesystems: $(grep -E 'devtmpfs|9p|ext4' /proc/filesystems | tr -s ' \t\n' ' ')"

# --- devtmpfs (the variant's own /dev provider; /init here deliberately uses tmpfs+mdev) ------
mkdir -p /mnt/dtmp
if mount -t devtmpfs devtmpfs /mnt/dtmp 2>/dev/null; then
	say "devtmpfs: PASS mounted, $(ls /mnt/dtmp | wc -l) nodes, console=$([ -c /mnt/dtmp/console ] && echo char-dev || echo MISSING)"
	say "devtmpfs: copro nodes in devtmpfs: $(cd /mnt/dtmp && ls -d literpc* lq copro_* dri 2>/dev/null | tr '\n' ' ')"
	umount /mnt/dtmp
else
	say "devtmpfs: FAIL could not mount"
fi

# --- 9p (mount_tag=pslshare, what psl mounts on /mnt/host) ------------------------------------
# The frozen stage B QEMU has no virtfs/slirp (its configure line predates B9), so a host share
# can only be mounted when the run was given one (B10K_9P=1 with a QEMU that supports -virtfs).
say "9p: fs registered: $(grep -cw 9p /proc/filesystems) transport driver: $(ls -d /sys/bus/virtio/drivers/9pnet_virtio 2>/dev/null || echo 'not registered')"
mkdir -p /mnt/host
if mount -t 9p -o trans=virtio,version=9p2000.L,msize=262144 pslshare /mnt/host 2>/tmp/9p.err; then
	say "9p: mount PASS $(ls /mnt/host 2>/dev/null | head -n 5 | tr '\n' ' ')"
	[ -f /mnt/host/b10k-host-file.txt ] && say "9p: host file reads '$(cat /mnt/host/b10k-host-file.txt)'"
	echo "written by the guest at uptime $(cut -d' ' -f1 /proc/uptime)" > /mnt/host/b10k-guest-wrote.txt 2>/dev/null
	say "9p: write back $(ok $?)"
	umount /mnt/host
else
	say "9p: no share on this run ($(tr -d '\n' < /tmp/9p.err)) - kernel side only, see above"
fi

# --- virtio-net (the SSH path) ----------------------------------------------------------------
say "netdevs: $(ls /sys/class/net | tr '\n' ' ')"
if [ -d /sys/class/net/eth0 ]; then
	say "virtio-net: eth0 present PASS driver=$(basename "$(readlink /sys/class/net/eth0/device/driver 2>/dev/null)" 2>/dev/null) mac=$(cat /sys/class/net/eth0/address)"
	ifconfig eth0 10.0.2.15 netmask 255.255.255.0 up 2>/dev/null
	say "virtio-net: after up: operstate=$(cat /sys/class/net/eth0/operstate) carrier=$(cat /sys/class/net/eth0/carrier 2>/dev/null) $(ifconfig eth0 | tr -s ' \n' ' ')"
	if ping -c 2 -W 3 10.0.2.2 > /tmp/ping.log 2>&1; then
		say "virtio-net: ping 10.0.2.2 PASS $(grep -E 'packets transmitted' /tmp/ping.log | tr -s ' ')"
	else
		say "virtio-net: no user-mode network on this run (frozen QEMU has no slirp); driver and link checked above"
	fi
else
	say "virtio-net: FAIL no eth0"
fi

# --- virtio-gpu / DRM (a Wayland compositor needs /dev/dri/cardN with a connected output) -----
say "drm class: $(ls /sys/class/drm 2>/dev/null | tr '\n' ' ')"
say "dri nodes: $(ls -l /dev/dri 2>/dev/null | tr -s ' ' | tr '\n' ';')"
for c in /sys/class/drm/card*-*/; do
	[ -d "$c" ] || continue
	say "drm connector $(basename "$c"): status=$(cat "$c/status" 2>/dev/null) enabled=$(cat "$c/enabled" 2>/dev/null) modes=$(tr '\n' ',' < "$c/modes" 2>/dev/null)"
done
say "drm driver: $(cat /sys/class/drm/card0/device/uevent 2>/dev/null | tr '\n' ' ')"
dmesg | grep -iE 'virtio_gpu|\[drm\]' | sed 's/^/b10k: drm-dmesg: /'

# --- framebuffer / fbcon: "is anything on the screen at all" without a compositor -----------
if [ -c /dev/fb0 ]; then
	say "fb0: name=$(cat /sys/class/graphics/fb0/name 2>/dev/null) size=$(cat /sys/class/graphics/fb0/virtual_size 2>/dev/null) bpp=$(cat /sys/class/graphics/fb0/bits_per_pixel 2>/dev/null) stride=$(cat /sys/class/graphics/fb0/stride 2>/dev/null)"
	# the kernel log is on tty0 as well (console=tty0 on the command line), so fbcon has drawn
	# text into the framebuffer: count the non-zero bytes of the first 1 MiB.
	nz=$(dd if=/dev/fb0 bs=4096 count=256 2>/dev/null | tr -d '\0' | wc -c)
	say "fb0: non-zero bytes in the first 1 MiB: $nz -> $([ "${nz:-0}" -gt 1000 ] && echo 'PASS something is drawn on the scanout' || echo 'FAIL scanout looks blank')"
	say "vtconsole: $(for v in /sys/class/vtconsole/vtcon*; do printf '%s=%s(bound=%s) ' "$(basename "$v")" "$(cat "$v/name" 2>/dev/null)" "$(cat "$v/bind" 2>/dev/null)"; done)"
	say "active vt: $(cat /sys/class/tty/tty0/active 2>/dev/null)"
else
	say "fb0: FAIL no /dev/fb0 (DRM_FBDEV_EMULATION off or fbdev not probed?)"
fi

# --- zram swap (psl-zram.service in the guest) -------------------------------------------------
if [ -d /sys/block/zram0 ]; then
	echo 64M > /sys/block/zram0/disksize 2>/dev/null
	say "zram: disksize=$(cat /sys/block/zram0/disksize) algorithm=$(sed 's/.*\[\([^]]*\)\].*/\1/' /sys/block/zram0/comp_algorithm)"
	mkswap /dev/zram0 > /tmp/mkswap.log 2>&1 && swapon /dev/zram0 2>>/tmp/mkswap.log
	say "zram: swapon $(ok $?) $(grep zram /proc/swaps | tr -s ' \t' ' ')"
	swapoff /dev/zram0 2>/dev/null
else
	say "zram: FAIL no /sys/block/zram0 (zram.ko not loaded?)"
fi

# --- virtio-input (compositor seat) ------------------------------------------------------------
say "input devices: $(ls /sys/class/input 2>/dev/null | tr '\n' ' ')"

# --- the co-processor nodes this whole stack exists for ---------------------------------------
for n in /dev/literpc_ctrl* /dev/literpc[0-9]* /dev/lq /dev/copro_sensor /dev/copro_ctrl \
         /dev/copro_tracker /dev/copro_als; do
	[ -e "$n" ] && say "copro node $(ls -l "$n" | tr -s ' ')"
done
say "loaded modules: $(cut -d' ' -f1 /proc/modules | sort | tr '\n' ' ')"
say "taint=$(cat /proc/sys/kernel/tainted)"
say "extra payload done"
