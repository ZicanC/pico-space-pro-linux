#!/bin/bash
set -uo pipefail
V=$1; W=/tmp/bs; rm -rf $W; mkdir -p $W/vr/lib/modules
REL=$(cat /kern/kernelrelease); MD=/kern/modules/lib/modules/$REL
# 相当于 vendor_boot ramdisk 的第一阶段模块：自编内核自己的 virtio_pci、virtio_blk、zram 及依赖（GKI 配置里它们是模块）
cp -r /kern/modules $W/mods; depmod -b $W/mods "$REL"
closure() { local m rel d; for m in "$@"; do rel=$(grep -E "(^|/)$m\.ko:" $W/mods/lib/modules/$REL/modules.dep | head -1); [ -n "$rel" ] || { echo "自编内核没有模块 $m" >&2; continue; }
  for d in $(echo "${rel#*:}" | tr ' ' '\n' | tac); do echo "$d"; done; echo "${rel%%:*}"; done | awk 'NF && !s[$0]++'; }
: > $W/vr/lib/modules/modules.load; : > $W/vr/lib/modules/modules.dep
for rel in $(closure virtio_pci virtio_blk zram); do
  b=$(basename $rel); cp $W/mods/lib/modules/$REL/$rel $W/vr/lib/modules/$b; echo "$b" >> $W/vr/lib/modules/modules.load
  deps=$(grep "^$rel:" $W/mods/lib/modules/$REL/modules.dep | cut -d: -f2- | tr ' ' '\n' | sed 's#.*/#/lib/modules/#' | tr '\n' ' ')
  echo "/lib/modules/$b: $deps" >> $W/vr/lib/modules/modules.dep
done
echo "第一阶段模块: $(tr '\n' ' ' < $W/vr/lib/modules/modules.load)"
(cd $W/vr && find . -mindepth 1 | LC_ALL=C sort | cpio -o -H newc --quiet) | lz4 -l -9 -q > $W/vr.cpio.lz4
cat $W/vr.cpio.lz4 /i/psl-initramfs.cpio.lz4 > $W/rd
# 串口驱动：等到登录后的 shell 提示符，逐条发命令，收集带 PSL-A1 前缀的输出，最后关机
cat > $W/drive.py <<'P'
import subprocess, sys, time, os, re, select
log = open(sys.argv[1], "wb"); cmd = sys.argv[2:]
p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0)
buf = b""
def pump(until, timeout):
    global buf
    end = time.time() + timeout
    while time.time() < end:
        r, _, _ = select.select([p.stdout], [], [], 1)
        if r:
            d = os.read(p.stdout.fileno(), 65536)
            if not d: return False
            log.write(d); log.flush(); buf += d
            if until and re.search(until, buf[-4000:]): return True
        if p.poll() is not None: return False
    return False
ok = pump(rb"root@[\w-]+[^\n]*# $|login: $", 900)
if ok and buf.rstrip().endswith(b"login:"):
    p.stdin.write(b"root\n"); ok = pump(rb"# $", 60)
print("LOGIN", "ok" if ok else "failed")
cmds = [
 "echo PSL-A1 kernel=$(uname -r) state=$(systemctl is-system-running --wait) failed=$(systemctl --failed --no-legend --plain | awk '{print $1}' | tr '\\n' ,)",
 "echo PSL-A1 dev=$(findmnt -n -o FSTYPE /dev) no-devtmpfs-marker=$([ -e /run/psl/no-devtmpfs ] && echo yes || echo no) device-units=$(systemctl list-units --type=device --no-legend | wc -l) ttyAMA0.device=$(systemctl is-active dev-ttyAMA0.device) udev=$(systemctl is-active systemd-udevd)",
 "echo PSL-A1 root=$(findmnt -n -o SOURCE,FSTYPE,OPTIONS / | cut -d, -f1 | tr ' ' ,) verity=$(sed -n 's/^VERITY_NAME=//p' /run/psl/state) slot=$(sed -n 's/^SLOT=//p' /run/psl/state)",
 "echo PSL-A1 vt=$(ls /dev/tty0 /dev/tty1 2>/dev/null | wc -l) vtcon=$(cat /sys/class/vtconsole/vtcon0/name 2>/dev/null | tr -d ' ') fb=$(grep -c . /proc/fb 2>/dev/null)",
 "echo PSL-A1 fhandle=$(grep -c '__arm64_sys_name_to_handle_at' /proc/kallsyms) autofs=$(ls /dev/autofs 2>/dev/null | wc -l) binfmt-automount=$(systemctl is-active proc-sys-fs-binfmt_misc.automount 2>/dev/null)",
 "echo PSL-A1 fs: squashfs=$(grep -c squashfs /proc/filesystems) btrfs-mod=$(modinfo -F filename btrfs 2>/dev/null | wc -l) tmpfs-xattr=$(touch /run/x && setfattr -n user.t -v 1 /run/x 2>&1 | wc -l) afalg=$(grep -c 'alg_bind\\|af_alg_register' /proc/kallsyms)",
 "echo PSL-A1 cfg: $(zcat /proc/config.gz | grep -E '^CONFIG_(DEVTMPFS|FHANDLE|AUTOFS_FS|VT|FRAMEBUFFER_CONSOLE|DRM_FBDEV_EMULATION|TMPFS_XATTR|SQUASHFS|CRYPTO_USER_API_HASH|KEY_DH_OPERATIONS|DM_ZERO|I2C_CHARDEV|USER_NS|PID_NS|SYSVIPC|CGROUP_PIDS|NF_TABLES)=' | tr '\\n' ' ')",
 "echo PSL-A1 cgroup=$(findmnt -n -o FSTYPE /sys/fs/cgroup) controllers=$(cat /sys/fs/cgroup/cgroup.controllers | tr ' ' ,) swap=$(swapon --noheadings --show=NAME | tr '\\n' ,) mods=$(cut -d' ' -f1 /proc/modules | sort | tr '\\n' ,)",
 "echo PSL-A1 ns: pidns-pid1=$(unshare --pid --fork --mount-proc sh -c 'echo $$' 2>&1) userns-uid=$(unshare -U -r id -u 2>&1) types=$(ls /proc/self/ns | tr '\\n' ,)",
 "echo PSL-A1 userspace=$(systemd-analyze time 2>/dev/null | sed -n 's/.*+ \\([0-9.]*[a-z]*\\) (userspace).*/\\1/p') tainted=$(cat /proc/sys/kernel/tainted) timeouts=$(journalctl -b -o cat | grep -c 'Timed out waiting for')",
 "journalctl -b -p warning -o cat --no-pager | grep -v '^$' | head -25 | sed 's/^/PSL-A1 warn: /'",
 "echo PSL-A1 done; systemctl poweroff",
]
if ok:
    for c in cmds:
        p.stdin.write(c.encode() + b"\n"); p.stdin.flush(); pump(rb"# $", 300)
    pump(None, 120)
try: p.wait(60)
except Exception: p.kill()
P
QEMU=(qemu-system-aarch64 -M virt,gic-version=3 -cpu max -smp 4 -m 2048 -nodefaults -display none -serial stdio -no-reboot -kernel /kern/Image -initrd $W/rd)
run() {  # $1=标签 $2=镜像 $3=cmdline
  echo "== $1"
  python3 $W/drive.py /logs/boot-stagea-$V-$1.raw "${QEMU[@]}" -append "console=ttyAMA0 panic=-1 $3" \
    -drive file=$2,format=raw,if=none,id=d0,snapshot=on -device virtio-blk-pci,drive=d0,romfile=
  tr -d '\r' < /logs/boot-stagea-$V-$1.raw > /logs/boot-stagea-$V-$1.log; rm -f /logs/boot-stagea-$V-$1.raw
  grep -aE "^PSL-A1|psl-init: (根文件系统|dm-verity|devtmpfs|模块阶段)|Kernel panic" /logs/boot-stagea-$V-$1.log | awk '!s[$0]++' | sed 's/^/   /'
}
{ run ext4 /r/psl-rootfs-aarch64.ext4 "psl.root=label:pslroot"
  run erofs /r/psl-rootfs-aarch64.erofs "psl.root=label:pslroot-ro"; } 2>&1 | tee /logs/boot-stagea-$V-summary.txt
n=$(grep -c "PSL-A1 kernel=.* state=running" /logs/boot-stagea-$V-summary.txt)
echo "RESULT: $n/2 次启动到 systemd running" | tee -a /logs/boot-stagea-$V-summary.txt
[ "$n" = 2 ]
