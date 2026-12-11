#!/bin/bash
# 在 psl-alarm-host 容器（--privileged）里验证 rootfs 镜像。由 verify-rootfs.sh 调用。
set -uo pipefail
IMG=/out/psl-rootfs-aarch64.ext4
PASS=0; FAIL=0
ok()   { echo "PASS: $*"; PASS=$((PASS+1)); }
bad()  { echo "FAIL: $*"; FAIL=$((FAIL+1)); }
chk()  { local d="$1"; shift; if out=$("$@" 2>&1); then ok "$d"; else bad "$d"; echo "$out" | tail -5 | sed 's/^/    /'; fi; }

echo "== 镜像: $(sha256sum $IMG)"
(cd /out && grep psl-rootfs SHA256SUMS | sha256sum -c --quiet -) && ok "SHA256SUMS 校验" || bad "SHA256SUMS 校验"
e2fsck -fn $IMG >/dev/null 2>&1 && ok "e2fsck -fn 无错误" || bad "e2fsck"
cp --sparse=always $IMG /tmp/w.ext4        # 可写副本，原镜像不动
M=/mnt/r; export M; mkdir -p $M; mount -o loop /tmp/w.ext4 $M
mount -t proc proc $M/proc; mount -t sysfs sys $M/sys; mount --rbind /dev $M/dev; mount -t tmpfs t $M/run; mount -t tmpfs t $M/tmp
cp /etc/resolv.conf $M/run/resolv.conf.host
C() { chroot $M "$@"; }
# 离线读单元文件（chroot 里 systemctl cat 会被忽略，systemd 262 的 systemctl --root 也不支持 cat）
cat > $M/tmp/ucat <<'UCAT'
#!/bin/bash
# 用法: ucat 单元名…  输出单元文件和全部 drop-in；找不到单元文件时返回 1
rc=0
for u in "$@"; do
  f=; for d in /etc/systemd/system /usr/lib/systemd/system; do [ -f "$d/$u" ] && { f="$d/$u"; break; }; [ -L "$d/$u" ] && [ "$(readlink "$d/$u")" != /dev/null ] && { f="$d/$u"; break; }; done
  [ -n "$f" ] || { echo "missing $u" >&2; rc=1; continue; }
  cat "$f"; for x in /usr/lib/systemd/system/$u.d/*.conf /etc/systemd/system/$u.d/*.conf; do [ -f "$x" ] && cat "$x"; done
done
exit $rc
UCAT
chmod 755 $M/tmp/ucat

echo "== chroot 基本检查"
chk "uname/bash/coreutils 可执行"        C /bin/bash -c 'ls / >/dev/null && id root && echo hi | sha256sum'
chk "包数量与清单一致"                 bash -c "[ \$(chroot $M pacman -Q | wc -l) = \$(grep -vc '^#' /out/packages.manifest) ]"
chk "pacman -Dk（数据库一致性）"        C pacman -Dk
chroot $M pacman -Qkk > /tmp/qkk.log 2>&1
# 允许的差异：我们改过的备份文件（/etc 下）、被规范化的 mtime、刻意删除的缓存
grep -E '^(warning|error)' /tmp/qkk.log | grep -vE 'database file for|filesystem: /run |systemd: /var/log/journal \(GID|Modification time mismatch|/etc/(locale.gen|shadow|gshadow|passwd|group|resolv.conf|fstab|hostname|machine-id|pacman.conf)|java-cacerts.jks|aux-cache|libutempter: /usr/lib/utempter/utempter' > /tmp/qkk.bad
chk "pacman -Qkk（所有包文件完整性，$(grep -c . /tmp/qkk.log) 行输出）" test ! -s /tmp/qkk.bad
[ -s /tmp/qkk.bad ] && head -20 /tmp/qkk.bad
chk "glibc 动态链接正常（sshd、sudo、systemctl）" C /bin/bash -c 'ldd /usr/bin/sshd /usr/bin/sudo /usr/bin/systemctl | grep -q "not found" && exit 1 || true'
chk "systemd 版本"                     C /usr/lib/systemd/systemd --version
chk "关键 unit 存在"                    C /bin/bash -c 'for u in systemd-networkd.service systemd-resolved.service sshd.service wpa_supplicant-nl80211@.service psl-devnodes.service pacman-init.service serial-getty@.service systemd-journald.service systemd-pstore.service psl-zram.service psl-wlan.service psl-usb-gadget.service psl-boot-success.service psl-thermal-guard.service psl-remoteproc.service psl-dump-info.service psl-hardware.target multi-user.target; do /tmp/ucat $u | grep -q "^\[Unit\]" || { echo missing $u; exit 1; }; done'
chk "预设单元已启用"                     C /bin/bash -c 'for u in systemd-networkd systemd-resolved sshd pacman-init psl-devnodes systemd-timesyncd systemd-pstore psl-initramfs-log; do systemctl is-enabled $u >/dev/null || { echo $u not enabled; exit 1; }; done'
chk "machine-id 为空（首启生成）"         test ! -s $M/etc/machine-id
chk "无 SSH 主机密钥、无 pacman 密钥环（首启生成）" bash -c "! ls $M/etc/ssh/ssh_host_* 2>/dev/null && [ ! -e $M/etc/pacman.d/gnupg ]"
chk "用户 psl 在 wheel，root 已锁定"       C /bin/bash -c 'id psl | grep -q wheel && passwd -S root | grep -q " L "'
chk "sudo 配置语法"                      C visudo -c
chk "sshd 配置语法"                      C /bin/bash -c 'ssh-keygen -A >/dev/null && sshd -t && rm -f /etc/ssh/ssh_host_*'
chk "busybox mdev 可用（无 devtmpfs 兜底）"  C busybox mdev --help
chk "locale 已生成"                      C /bin/bash -c 'locale -a | grep -q zh_CN.utf8'
chk "Android 挂载点存在"                 C /bin/bash -c 'ls -d /vendor /vendor_dlkm /system_dlkm /odm /android'
chk "没有内核包（阶段 A 用原厂内核）"       bash -c "! chroot $M pacman -Qq | grep -E '^linux(-aarch64)?$'"
chk "dmsetup/lpdump 可用（映射 super 用）"   C /bin/bash -c 'command -v dmsetup && command -v lpdump'
chk "pacman 本地库在 /usr/lib/psl/pacman（参照 SteamOS），/var 里没有" bash -c "grep -q '^DBPath *= */usr/lib/psl/pacman/' $M/etc/pacman.conf && [ \$(ls $M/usr/lib/psl/pacman/local | wc -l) -gt 100 ] && [ ! -d $M/var/lib/pacman/local ]"
chk "iptables 是 legacy 后端，没有 nftables（原厂 GKI 没有 NF_TABLES）" bash -c "chroot $M iptables -V | grep -q legacy && ! chroot $M pacman -Qq nftables 2>/dev/null"
chk "没有 lvm2、i2c-tools、man-db"        bash -c "! chroot $M pacman -Qq lvm2 i2c-tools man-db 2>/dev/null | grep -q ."
chk "headless 调试工具"                   C /bin/bash -c 'command -v tmux tcpdump rsync trace-cmd strace evtest'
chk "archlinux-keyring-wkd-sync.timer 已屏蔽、systemd-homed 未启用" C /bin/bash -c '[ "$(systemctl is-enabled archlinux-keyring-wkd-sync.timer 2>/dev/null)" = masked ] && ! systemctl is-enabled systemd-homed.service >/dev/null 2>&1'
chk "PSL 单元与工具（usb-gadget、boot-success、next-boot、bootstate）" C /bin/bash -c '/tmp/ucat psl-usb-gadget.service psl-boot-success.service | grep -q "^ExecStart=/usr/lib/psl/" && test -x /usr/bin/psl-next-boot -a -x /usr/lib/psl/bootstate -a -x /usr/lib/psl/usb-gadget && systemctl is-enabled psl-boot-success.service >/dev/null'
chk "wpa_supplicant：覆盖单元与软件包相比只少了 2 行设备依赖，由 psl-wlan 拉起，没有配置就跳过" C /bin/bash -c 'U=/usr/lib/systemd/system/wpa_supplicant-nl80211@.service E=/etc/systemd/system/wpa_supplicant-nl80211@.service; [ "$( { grep -v "^#" $U | grep -vxFf <(grep -v "^#" $E); grep -v "^#" $E | grep -vxFf <(grep -v "^#" $U); } | wc -l)" = 2 ] && ! /tmp/ucat wpa_supplicant-nl80211@.service | grep -q "sys-subsystem-net-devices" && /tmp/ucat wpa_supplicant-nl80211@.service | grep -q "^ConditionPathExists=/etc/wpa_supplicant/wpa_supplicant-nl80211-%I.conf" && systemctl is-enabled psl-wlan.service >/dev/null'
chk "coredump 不走 usermode helper（原厂 STATIC_USERMODEHELPER_PATH 为空）" C /bin/bash -c 'grep -q "^kernel.core_pattern=/" /etc/sysctl.d/50-coredump.conf'
chk "sshd 也认 /etc/ssh/authorized_keys.d/%u" C /bin/bash -c 'ssh-keygen -A >/dev/null && sshd -T 2>/dev/null | grep -qi "authorizedkeysfile .ssh/authorized_keys /etc/ssh/authorized_keys.d/%u"; rc=$?; rm -f /etc/ssh/ssh_host_*; exit $rc'
chk "默认目标 multi-user，休眠目标和 systemd-backlight 已屏蔽，电源键策略" C /bin/bash -c '[ "$(readlink /etc/systemd/system/default.target)" = /usr/lib/systemd/system/multi-user.target ] && for t in sleep.target suspend.target hibernate.target systemd-backlight@.service; do [ "$(readlink /etc/systemd/system/$t)" = /dev/null ] || exit 1; done && grep -q "^HandlePowerKey=poweroff" /etc/systemd/logind.conf.d/10-psl-power.conf'
chk "psl-hardware.target、温控、remoteproc、dump-info 已就位并启用" C /bin/bash -c 'systemctl is-enabled psl-hardware.target psl-thermal-guard.service psl-dump-info.service >/dev/null && /tmp/ucat psl-remoteproc.service | grep -q ConditionPathIsDirectory=/sys/class/remoteproc && test -x /usr/bin/psl-calib-backup'
chk "安全守护进程不会被 OOM 杀掉（thermal-guard、psl-devnodes）" C /bin/bash -c '/tmp/ucat psl-thermal-guard.service psl-devnodes.service | grep -c "^OOMScoreAdjust=-1000" | grep -qx 2'
# 温控守护：用假 sysfs 驱动 --once，检查分级和动作（PSL_THERMAL_DRYRUN 只打印动作）
FS=$M/tmp/fakesys; rm -rf $FS
mkz() { mkdir -p $FS/class/thermal/thermal_zone$1; echo "$2" > $FS/class/thermal/thermal_zone$1/type; echo "$3" > $FS/class/thermal/thermal_zone$1/temp; }
mkdir -p $FS/devices/platform/soc/0.pwm-tach-fan $FS/devices/system/cpu/cpufreq/policy0; echo 0 > $FS/devices/platform/soc/0.pwm-tach-fan/rpm
echo "300000 1200000 2400000" > $FS/devices/system/cpu/cpufreq/policy0/scaling_available_frequencies; echo 2400000 > $FS/devices/system/cpu/cpufreq/policy0/scaling_max_freq
TG() { chroot $M env PSL_SYSFS=/tmp/fakesys PSL_THERMAL_DRYRUN=1 /usr/lib/psl/thermal-guard --once; }
chk "温控：没有 thermal zone 时不报错" bash -c "$(declare -f TG); TG | grep -q 'level=none zones=0'"
mkz 0 cpu-0-0 45000; mkz 1 skin-msm-therm 30000; mkz 2 battery 30000
chk "温控：正常温度 → ok" bash -c "$(declare -f TG); TG | grep -q 'PSL-THERMAL level=ok zones=3'"
echo 80000 > $FS/class/thermal/thermal_zone0/temp
chk "温控：soc 80 °C → WARN，风扇拉满、CPU 压到最低频" bash -c "$(declare -f TG); out=\$(TG); echo \"\$out\" | grep -q 'level=warn' && echo \"\$out\" | grep -q 'echo 7100 >' && echo \"\$out\" | grep -q 'echo 300000 >'"
echo 30000 > $FS/class/thermal/thermal_zone0/temp; echo 53000 > $FS/class/thermal/thermal_zone1/temp
chk "温控：外壳 53 °C → CRIT（单次只计数，不立即关机）" bash -c "$(declare -f TG); out=\$(TG); echo \"\$out\" | grep -q 'level=crit' && ! echo \"\$out\" | grep -q poweroff"
echo 30000 > $FS/class/thermal/thermal_zone1/temp; mkz 3 pm8550_tz 90000; echo hot > $FS/class/thermal/thermal_zone3/trip_point_0_type; echo 93000 > $FS/class/thermal/thermal_zone3/trip_point_0_temp
chk "温控：接近设备树的 hot 触发点（减 5 °C）→ CRIT" bash -c "$(declare -f TG); TG | grep -q 'level=crit.*pm8550_tz'"
# 状态机（按顺序喂温度）：只出现一次的 CRIT 毛刺之后降温，CPU 和 GPU 的限频都要恢复；
# 达到 CRIT_COUNT 时，先在本服务 cgroup 之外布置强制关机兜底，再请求关机
mkdir -p $FS/class/kgsl/kgsl-3d0/devfreq; echo "220000000 500000000 900000000" > $FS/class/kgsl/kgsl-3d0/devfreq/available_frequencies
echo 900000000 > $FS/class/kgsl/kgsl-3d0/devfreq/max_freq; echo 2400000 > $FS/devices/system/cpu/cpufreq/policy0/cpuinfo_max_freq
rm -rf $FS/class/thermal/thermal_zone*; mkz 0 nsphvx-0 50000
echo hot > $FS/class/thermal/thermal_zone0/trip_point_0_type; echo 90000 > $FS/class/thermal/thermal_zone0/trip_point_0_temp
cat > $M/tmp/tg-seq.sh <<'S'
. /usr/lib/psl/thermal-guard
z=/tmp/fakesys/class/thermal/thermal_zone0
for t in 50000 86000 60000 60000; do echo $t > $z/temp; step; done
echo "--- CRIT_COUNT=1"
CRIT_COUNT=1; echo 86000 > $z/temp; step
S
chroot $M env PSL_SYSFS=/tmp/fakesys PSL_THERMAL_DRYRUN=1 PSL_THERMAL_LIB=1 /bin/sh /tmp/tg-seq.sh > /tmp/tg-seq.out 2>&1
chk "温控：CRIT 一次后降温，CPU 与 GPU 限频都恢复" bash -c "grep -q 'echo 300000 >' /tmp/tg-seq.out && grep -q 'echo 220000000 >' /tmp/tg-seq.out && grep -q '取消限频' /tmp/tg-seq.out && grep -q 'policy0/cpuinfo_max_freq' /tmp/tg-seq.out && grep -q 'echo 900000000 >' /tmp/tg-seq.out" || cat /tmp/tg-seq.out
chk "温控：关机前先在本服务 cgroup 之外布置强制关机兜底（systemd-run）" bash -c "sed -n '/CRIT_COUNT=1/,\$p' /tmp/tg-seq.out | grep 'ACTION' > /tmp/tg-act; a=\$(grep -n 'systemd-run .*psl-thermal-poweroff-fallback' /tmp/tg-act | cut -d: -f1); b=\$(grep -n 'systemctl poweroff || true' /tmp/tg-act | cut -d: -f1); [ -n \"\$a\" ] && [ -n \"\$b\" ] && [ \$a -lt \$b ]" || cat /tmp/tg-seq.out
rm -rf $FS
if grep -q 'dev_autologin=0' /out/build-info.txt; then
  chk "正式镜像：没有串口 root 自动登录、sudo 要口令" bash -c "[ ! -e $M/etc/systemd/system/serial-getty@.service.d/10-psl-autologin.conf ] && ! grep -q NOPASSWD $M/etc/sudoers.d/10-wheel"
else
  chk "开发镜像：wheel 免密 sudo（psl 口令锁定、只能公钥登录）、串口 root 自动登录" bash -c "grep -qx '%wheel ALL=(ALL:ALL) NOPASSWD: ALL' $M/etc/sudoers.d/10-wheel && [ -e $M/etc/systemd/system/serial-getty@.service.d/10-psl-autologin.conf ]"
fi
chk "参照 Steam Frame 的小改动：启动成功要求目标 active（Requisite）、补建家目录、WLAN 固定 MAC 策略、RT 不拉满频率" C /bin/bash -c '/tmp/ucat psl-boot-success.service | grep -qx "Requisite=multi-user.target" && systemctl is-enabled psl-create-homedir.service >/dev/null && test -x /usr/lib/psl/create-homedir -a -x /usr/bin/mkhomedir_helper && grep -qx "MACAddressPolicy=persistent" /etc/systemd/network/80-psl-keep-wlan-name.link && grep -qx -- "-kernel.sched_util_clamp_min_rt_default = 0" /etc/sysctl.d/40-psl-stock-gki.conf'
chk "create-homedir：家目录不存在时用 /etc/skel 建立，属主是 UID 1000 的用户" C /bin/bash -c 'mv /home/psl /home/psl.keep && /usr/lib/psl/create-homedir >/dev/null && [ "$(stat -c %u:%a /home/psl)" = 1000:700 ] && test -f /home/psl/.bashrc; rc=$?; rm -rf /home/psl; mv /home/psl.keep /home/psl; exit $rc'
chk "core 文件目录所有用户可写（sticky），sshd 没有被调成 OOM 免杀（会传给所有会话）" bash -c "grep -q '^kernel.core_pattern=/var/lib/psl/cores/' $M/etc/sysctl.d/50-coredump.conf && grep -q '^d /var/lib/psl/cores 1777 ' $M/usr/lib/tmpfiles.d/psl-cores.conf && [ ! -e $M/etc/systemd/system/sshd.service.d/10-psl.conf ]"
chk "原厂内核上必然失败的单元已屏蔽（coredumpd、binfmt automount），binfmt_misc 直接挂载" C /bin/bash -c 'for u in systemd-coredumpd.service systemd-coredump-register.service systemd-coredump.socket proc-sys-fs-binfmt_misc.automount; do [ "$(readlink /etc/systemd/system/$u)" = /dev/null ] || exit 1; done; test -L /etc/systemd/system/sysinit.target.wants/proc-sys-fs-binfmt_misc.mount'
chk "sysctl：非特权 bpf 关闭、kmsg 不限速；journald 只把 notice 以上转发到 kmsg" C /bin/bash -c 'grep -q "^kernel.unprivileged_bpf_disabled = 2" /etc/sysctl.d/40-psl-stock-gki.conf && grep -q "^MaxLevelKMsg=notice" /etc/systemd/journald.conf.d/10-psl.conf'
chk "没有 iwd（原厂 GKI 缺 AF_ALG/KEY_DH_OPERATIONS），有 wpa_supplicant" bash -c "! chroot $M pacman -Qq iwd 2>/dev/null && chroot $M pacman -Qq wpa_supplicant"
chk "zram 交换由 psl-zram 负责（不依赖设备单元、不用会等 udev 的 zramctl），没有 zram-generator" C /bin/bash -c 'systemctl is-enabled psl-zram.service >/dev/null && ! pacman -Qq zram-generator 2>/dev/null && test -x /usr/lib/psl/zram-swap && ! grep -v "^[[:space:]]*#" /usr/lib/psl/zram-swap | grep -q zramctl'
chk "serial-getty：覆盖单元与软件包相比只有设备依赖那 3 行差异，节点不存在时跳过，ttynull 已屏蔽" C /bin/bash -c 'U=/usr/lib/systemd/system/serial-getty@.service E=/etc/systemd/system/serial-getty@.service; [ "$( { grep -v "^#" $U | grep -vxFf <(grep -v "^#" $E); grep -v "^#" $E | grep -vxFf <(grep -v "^#" $U); } | wc -l)" = 3 ] && ! /tmp/ucat serial-getty@.service | grep -q "dev-%i\.device" && /tmp/ucat serial-getty@.service | grep -q "^ConditionPathExists=/dev/%I" && [ "$(readlink /etc/systemd/system/serial-getty@ttynull.service)" = /dev/null ]'
chk "gen-unit-overrides 重新生成的结果与镜像里一致，pacman hook 已就位" C /bin/bash -c 'mkdir -p /tmp/g && cp /etc/systemd/system/serial-getty@.service /etc/systemd/system/wpa_supplicant-nl80211@.service /tmp/g/ && /usr/lib/psl/gen-unit-overrides && [ "$(cat /tmp/g/serial-getty@.service /tmp/g/wpa_supplicant-nl80211@.service | sha256sum)" = "$(cat /etc/systemd/system/serial-getty@.service /etc/systemd/system/wpa_supplicant-nl80211@.service | sha256sum)" ] && grep -q "^Exec = /usr/lib/psl/gen-unit-overrides" /usr/share/libalpm/hooks/20-psl-unit-overrides.hook'
chk "gen-unit-overrides：上游单元格式变了时报错并保留原文件" C /bin/bash -c 'R=/tmp/gr; mkdir -p $R/usr/lib/systemd/system $R/etc/systemd/system; sed "s/^BindsTo=dev-%i.device$/BindsTo=dev-%i.device foo.service/" /usr/lib/systemd/system/serial-getty@.service > $R/usr/lib/systemd/system/serial-getty@.service; echo old > $R/etc/systemd/system/serial-getty@.service; ! /usr/lib/psl/gen-unit-overrides $R 2>/dev/null && [ "$(cat $R/etc/systemd/system/serial-getty@.service)" = old ]'
chk "没有安装 linux-firmware*（设备固件来自 vendor/modem 分区）" bash -c "! chroot $M pacman -Qq | grep -q '^linux-firmware'"
chk "journald 持久化且限额"               C /bin/bash -c 'grep -q "^Storage=persistent" /etc/systemd/journald.conf.d/10-psl.conf && grep -q "^SystemMaxUse=" /etc/systemd/journald.conf.d/10-psl.conf'
chk "psl-factory-reset 在没有独立 var 时拒绝执行" C /bin/bash -c '! psl-factory-reset var 2>/dev/null && [ ! -e /var/lib/psl/factory-reset ]'

echo "== 只读根变体（erofs）"
E=/out/psl-rootfs-aarch64.erofs
(cd /out && grep psl-rootfs-aarch64.erofs SHA256SUMS | sha256sum -c --quiet -) && ok "erofs SHA256SUMS 校验" || bad "erofs SHA256SUMS 校验"
mkdir -p $M/run/e && cp $E $M/run/e/r.erofs
chk "fsck.erofs（rootfs 自带的 erofs-utils）"  C fsck.erofs /run/e/r.erofs
if mkdir -p /mnt/e && mount -t erofs -o loop,ro $E /mnt/e 2>/dev/null; then
  (cd /mnt/e && find . -xdev -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum) > /tmp/erofs.sha256
  chk "erofs 与 ext4 内容逐文件一致（$(wc -l < /tmp/erofs.sha256) 个文件）" diff -q /tmp/erofs.sha256 /out/tree.sha256
  umount /mnt/e
else
  echo "SKIP: 容器内核不能挂载 erofs，只做了 fsck.erofs"
fi
rm -rf $M/run/e

echo "== pacman 联网工作（在可写副本里初始化密钥环、同步数据库）"
cp $M/run/resolv.conf.host $M/run/systemd-resolv.tmp 2>/dev/null
rm -f $M/etc/resolv.conf; cp /etc/resolv.conf $M/etc/resolv.conf
chk "pacman-key --init/--populate"        C /bin/bash -c 'pacman-key --init >/dev/null 2>&1 && pacman-key --populate archlinuxarm >/dev/null 2>&1'
chk "pacman -Sy"                          C pacman -Sy --noconfirm
chk "pacman -Si openssh"                  C pacman -Si openssh
chk "pacman -Sw（下载并验签一个包）"         C pacman -Sw --noconfirm --cachedir /var/cache/pacman/pkg tree
umount -R -l $M/dev; umount $M/proc $M/sys $M/run $M/tmp
# 还原成镜像本来的状态，再去 nspawn 启动
rm -rf $M/etc/pacman.d/gnupg $M/usr/lib/psl/pacman/sync/* $M/var/cache/pacman/pkg/*; ln -sf /run/systemd/resolve/stub-resolv.conf $M/etc/resolv.conf

echo "== systemd-nspawn 启动到 multi-user.target"
cat > /tmp/psl-boottest.service <<'U'
[Unit]
Description=PSL boot test
[Service]
Type=idle
StandardOutput=journal+console
# 结果同时写进镜像里的文件：控制台上 agetty 会 vhangup，后面的输出可能丢
ExecStart=/bin/sh -c 'st=$(systemctl is-system-running --wait); { echo "PSL-BOOTTEST state=$st"; echo "PSL-BOOTTEST target=$(systemctl is-active multi-user.target)"; systemctl --failed --no-legend --plain | sed "s/^/PSL-BOOTTEST failed: /"; systemd-analyze 2>/dev/null | head -1 | sed "s/^/PSL-BOOTTEST /"; } | tee /var/tmp/psl-boottest.out; sync; systemctl poweroff'
U
mount -t tmpfs tmpfs /run; tr -d - < /proc/sys/kernel/random/uuid > /etc/machine-id   # 宿主容器自己的 machine-id（nspawn 需要）
timeout 180 systemd-nspawn -q --register=no --keep-unit --uuid=$(tr -d - < /proc/sys/kernel/random/uuid) -D $M \
  --bind-ro=/tmp/psl-boottest.service:/etc/systemd/system/psl-boottest.service \
  --bind-ro=/dev/null:/etc/systemd/system/console-getty.service \
  -b systemd.unit=multi-user.target systemd.wants=psl-boottest.service > /tmp/nspawn.log 2>&1
echo "nspawn exit=$?"
grep -E "PSL-BOOTTEST|Reached target|Failed to start|FAILED" /tmp/nspawn.log | head -40
# 容器里的 console-getty 会在 /dev/console 上 vhangup（只为这个测试屏蔽它）；结果以镜像里的文件为准
cat $M/var/tmp/psl-boottest.out >> /tmp/nspawn.log 2>/dev/null; rm -f $M/var/tmp/psl-boottest.out
grep -q "PSL-BOOTTEST target=active" /tmp/nspawn.log && grep -q "PSL-BOOTTEST state=running" /tmp/nspawn.log && ok "nspawn: multi-user.target active，state=running（没有失败的单元）" || { bad "nspawn: multi-user.target / state=running"; tail -40 /tmp/nspawn.log; }
chk "nspawn：没有单元文件诊断（未知键、解析失败等）和排序环" bash -c "! grep -E 'Found ordering cycle|\.(service|socket|target|mount|timer|path|swap|conf|network|link):[0-9]+: ' /tmp/nspawn.log"
cp /tmp/nspawn.log /out/nspawn-boot.log
umount $M
echo "== 结果: PASS=$PASS FAIL=$FAIL"
[ $FAIL = 0 ]
