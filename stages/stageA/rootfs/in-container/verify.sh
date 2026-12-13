#!/bin/bash
# 在 psl-alarm-host 容器（--privileged）里验证 rootfs 镜像。由 verify-rootfs.sh 调用。
set -uo pipefail
IMG=/out/psl-rootfs-aarch64.ext4
PASS=0; FAIL=0
ok()   { echo "PASS: $*"; PASS=$((PASS+1)); }
bad()  { echo "FAIL: $*"; FAIL=$((FAIL+1)); }
chk()  { local d="$1"; shift; if out=$("$@" 2>&1); then ok "$d"; else bad "$d"; echo "$out" | tail -5 | sed 's/^/    /'; fi; }
# PSL_VERIFY_EROFS_DIR（Builder VM 后端，见 ../verify-rootfs.sh）：这里的内核不能挂载 erofs（Builder VM 的 linux-aarch64 没有
# EROFS），要挂 erofs 的两项不在这里跑：同一个 updtest、同样的判据说明和 tree.sha256 写进这个目录，由 erofs-vm-pack.sh 打成
# 设备虚拟机的启动包，宿主在阶段 A 的测试内核（EROFS 编进内核，配置对齐原厂 GKI）上用 erofs-vm-check.sh 跑这两项
EVM=${PSL_VERIFY_EROFS_DIR:-}; DEFER=0
D_UPD="psl-update 全流程（容器里用 loop 设备当另一个槽）：签名/篡改/兼容性/大小检查，流式安装，回读校验，var 与 /etc 白名单，boot-ok，防降级，ETC_KEEP=all"
D_EROFS="erofs 与 ext4 内容逐文件一致（@N@ 个文件）"
defer() { mkdir -p "$EVM/ctl"; echo "DEFER: $1（在设备虚拟机里跑）"; DEFER=$((DEFER+1)); }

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

echo "== 回归：pacman 仓库、产物发布方式、zram 重复执行"
source /src/rootfs.conf
chk "pacman.conf 只列出锁定过的仓库（$ALARM_REPOS），没有 ALARM 默认的 [aur]" C /bin/bash -c "[ \"\$(pacman-conf --repo-list | xargs)\" = '$ALARM_REPOS' ] && ! grep -q '^\[aur\]' /etc/pacman.conf"
source /src/in-container/publish.sh
chk "publish：内容相同时目标文件完全不动（inode、mtime 不变）" bash -c '
  source /src/in-container/publish.sh; d=/tmp/pub; rm -rf $d; mkdir -p $d; echo v1 > $d/src
  publish $d/src $d/dst 444 && touch -d "2020-01-01" $d/dst && a=$(stat -c "%i %Y %a" $d/dst) && publish $d/src $d/dst 444 && [ "$a" = "$(stat -c "%i %Y %a" $d/dst)" ] && [ "${a##* }" = 444 ]'
chk "publish：内容变了用 rename 替换（新 inode），旧文件的硬链接和已打开的句柄仍是旧内容，不留临时文件" bash -c '
  d=/tmp/pub; source /src/in-container/publish.sh; ln $d/dst $d/hard; exec 9< $d/dst; i=$(stat -c %i $d/dst); echo v2 > $d/src
  publish $d/src $d/dst 444 && [ "$(stat -c %i $d/dst)" != "$i" ] && [ "$(cat $d/dst)" = v2 ] && [ "$(cat $d/hard)" = v1 ] && [ "$(cat <&9)" = v1 ] && [ -z "$(ls -A $d | grep "\.new\.")" ]'
chk "发布的镜像是只读文件（0444；宿主一侧由 build-rootfs.sh 再设一次），构建脚本不再往 /out 里 cp 覆盖" bash -c "[ \"\$(stat -c %a $IMG)\" = 444 ] && [ \"\$(stat -c %a /out/psl-rootfs-aarch64.erofs)\" = 444 ] && ! grep -nE '^[^#]*(cp|truncate|mkfs)[^#|]* /out/' /src/in-container/mkrootfs.sh"
# zram-swap 用伪造的 sysfs 跑（PSL_ZRAM_SYSFS/DEV/SWAPS）：三种“重复执行”的情况
cat > $M/tmp/zramtest <<'Z'
#!/bin/bash
set -u; Z=/usr/lib/psl/zram-swap; T=/tmp/zr
mk() { rm -rf $T; mkdir -p $T/sys/class/zram-control $T/sys/block/zram0 $T/dev; echo "${1:-0}" > $T/sys/block/zram0/disksize; : > $T/sys/block/zram0/reset; echo "lzo [lz4]" > $T/sys/block/zram0/comp_algorithm; : > $T/swaps; }
run() { PSL_ZRAM_SYSFS=$T/sys PSL_ZRAM_DEV=$T/dev PSL_ZRAM_SWAPS=$T/swaps $Z "$@"; }
# 1) 已经有 zram 交换在用：start 什么都不做，返回 0
mk 1073741824; printf '%s/zram0 partition 1048572 0 100\n' $T/dev > $T/swaps
out=$(run start); rc=$?
[ $rc = 0 ] && echo "$out" | grep -q "不重复配置" && [ "$(cat $T/sys/block/zram0/disksize)" = 1073741824 ] && [ ! -s $T/sys/block/zram0/reset ] || { echo "case1 rc=$rc: $out"; exit 1; }
# 2) 上次失败留下的设备（设了 disksize、不在交换里）：reset 后复用同一个，不去 hot_add（这里没有 hot_add，去读就会失败）；
#    节点是个打不开的块设备 → mkswap 失败 → 退出前再 reset 一次，返回 1
mk 1073741824; mknod $T/dev/zram0 b 7 250
out=$(run start 2>&1); rc=$?
[ $rc = 1 ] && echo "$out" | grep -q "复用上次没配置完的 zram0" && echo "$out" | grep -q "已把 zram0 reset 回未配置状态" && ! echo "$out" | grep -q hot_add || { echo "case2 rc=$rc: $out"; exit 1; }
# 3) 节点不存在：按 sysfs 的设备号自己 mknod，不干等 mdev
mk 0; echo "7:251" > $T/sys/block/zram0/dev
out=$(run start 2>&1); [ -b $T/dev/zram0 ] && [ "$(stat -c %t:%T $T/dev/zram0)" = "7:fb" ] || { echo "case3: $out"; ls -la $T/dev; exit 1; }
# 4) stop：配置过但不在交换里的设备也 reset
mk 1073741824; run stop; [ "$(cat $T/sys/block/zram0/reset)" = 1 ] || { echo case4; exit 1; }
Z
chmod 755 $M/tmp/zramtest
chk "zram-swap 可以重复执行：已在用时不动；半途失败的设备 reset 后复用、失败时自己收拾；节点自己建" C /tmp/zramtest

echo "== A6：槽镜像（erofs + dm-verity）与更新工具"
E=/out/psl-rootfs-aarch64.erofs
VROOT=$(sed -n 's/^verity_root_hash=//p' /out/build-info.txt); ED=$(sed -n 's/.*erofs_data_size=\([0-9]*\).*/\1/p' /out/build-info.txt)
mkdir -p $M/run/e; mount --bind /out $M/run/e
chk "槽镜像：veritysetup verify 通过（root hash 来自 build-info.txt），头里的 root hash 相同" C /bin/bash -c "veritysetup verify --hash-offset=$((ED + 4096)) /run/e/psl-rootfs-aarch64.erofs /run/e/psl-rootfs-aarch64.erofs $VROOT && [ \"\$(dd if=/run/e/psl-rootfs-aarch64.erofs bs=4096 skip=$((ED / 4096)) count=1 status=none | tr -d '\\0' | sed -n 's/^root_hash=//p')\" = $VROOT ] && [ ${#VROOT} = 64 ]"
umount $M/run/e
chk "镜像身份 /usr/lib/psl/image-info（版本、COMPAT、发布序号），与 build-info.txt 一致" C /bin/bash -c ". /usr/lib/psl/image-info && [ \"\$COMPAT\" = '$ROOTFS_COMPAT' ] && [ \"\$IMAGE_SEQ\" = '$ROOTFS_SEQ' ] && grep -q \"^image_version=\$IMAGE_VERSION compat=\$COMPAT\$\" /dev/stdin" < /out/build-info.txt
chk "更新工具就位（psl-update、mkverity、mkupdate、bootstate setm、keep 白名单），psl-boot-success 调用 psl-update boot-ok" C /bin/bash -c 'test -x /usr/bin/psl-update -a -x /usr/lib/psl/mkverity -a -x /usr/lib/psl/mkupdate -a -s /usr/lib/psl/update-keep.conf && grep -q setm /usr/lib/psl/bootstate && /tmp/ucat psl-boot-success.service | grep -q "^ExecStart=/usr/bin/psl-update boot-ok" && command -v veritysetup openssl rsync dmsetup >/dev/null'
# psl-update install 的全流程，在容器里跑：两个 loop 设备当作另一个槽的 psl_root1 / psl_var1，tmpfs 当作 psl_meta
cat > $M/tmp/updtest <<'Z'
#!/bin/bash
set -u; T=/tmp/upd; rm -rf $T; mkdir -p $T/tree/usr/lib/psl $T/tree/var/lib/newpkg $T/tree/etc; cd $T
fail() { echo "updtest: $*"; exit 1; }
cp /usr/lib/psl/image-info tree/usr/lib/psl/; echo "from new image" > tree/var/lib/newpkg/state; echo new > tree/etc/issue
mkfs.erofs --quiet -T0 new.img tree && /usr/lib/psl/mkverity new.img --salt 0a0b > new.info || fail mkverity
openssl genpkey -algorithm ed25519 -out key.pem 2>/dev/null && openssl pkey -in key.pem -pubout -out pub.pem || fail genpkey
openssl genpkey -algorithm ed25519 -out other.pem 2>/dev/null
COMPAT=$(sed -n 's/^COMPAT=//p' /usr/lib/psl/image-info); SEQ=$(sed -n 's/^IMAGE_SEQ=//p' /usr/lib/psl/image-info)
[ "$SEQ" -ge 1 ] || fail "image-info 里没有 IMAGE_SEQ（或小于 1）"
/usr/lib/psl/mkupdate new.img signed.tar --version 9.9.9-test --seq $SEQ --compat "$COMPAT" --key key.pem > /dev/null || fail mkupdate
/usr/lib/psl/mkupdate new.img unsigned.tar --version 9.9.9-test --seq $SEQ --compat "$COMPAT" > /dev/null
/usr/lib/psl/mkupdate new.img wrongkey.tar --version 9.9.9-test --seq $SEQ --compat "$COMPAT" --key other.pem > /dev/null
/usr/lib/psl/mkupdate new.img older.tar --version 9.9.8-old --seq $((SEQ - 1)) --compat "$COMPAT" --key key.pem > /dev/null
/usr/lib/psl/mkupdate new.img newer.tar --version 9.9.10-new --seq $((SEQ + 5)) --compat "$COMPAT" --key key.pem > /dev/null
/usr/lib/psl/mkupdate new.img needapi.tar --version 9.9.9-test --seq $SEQ --min-initramfs 7 --compat "$COMPAT" --key key.pem > /dev/null
/usr/lib/psl/mkupdate new.img compat.tar --version 9.9.9-test --seq $SEQ --compat some-other-device --key key.pem > /dev/null
[ "$(tar -tf signed.tar | tr '\n' ' ')" = "manifest manifest.sig rootfs.img " ] || fail "成员顺序：$(tar -tf signed.tar | tr '\n' ' ')"
# 篡改：签名之后改 manifest（版本号）；以及镜像被改（manifest 没变，回读的 SHA-256 对不上）
mkdir x; tar -C x -xf signed.tar; sed -i 's/^VERSION=.*/VERSION=6.6.6-evil/' x/manifest; tar -C x -cf tampered.tar manifest manifest.sig rootfs.img
tar -C x -xf signed.tar; printf '\377' | dd of=x/rootfs.img bs=1 seek=5000 conv=notrunc status=none; tar -C x -cf badimg.tar manifest manifest.sig rootfs.img
truncate -s 32M root1.img var1.img
LR=$(losetup -f --show root1.img) && LV=$(losetup -f --show var1.img) || fail losetup
trap 'umount /run/psl/meta 2>/dev/null; losetup -d $LR $LV 2>/dev/null' EXIT
mkdir -p /run/psl/meta; mount -t tmpfs t /run/psl/meta; : > /run/psl/meta/bootstate
printf 'SLOTTED=1\nSLOT=0\nACTIVE=0\nROOT_MODE=ro\nROOT_DEV=/dev/mapper/psl_root0-verity\nVERITY_NAME=\nOTHER_SLOT=1\nOTHER_ROOT_DEV=%s\nOTHER_VAR_DEV=%s\nINITRAMFS_API=1\n' $LR $LV > /run/psl/state
B=/usr/lib/psl/bootstate
# /etc 的 overlay 上层和 /var 里的内容（容器里没有真的 overlay，直接放文件）
U=/var/lib/overlays/etc/upper; mkdir -p $U/ssh $U/psl/update-keys /var/lib/mydata /var/cache/junk
cp pub.pem $U/psl/update-keys/test.pem; echo myhost > $U/hostname; echo secret > $U/ssh/ssh_host_ed25519_key; echo stale > $U/issue; echo keep-me > /var/lib/mydata/file; echo junk > /var/cache/junk/big
exp_fail() {  # $1=说明 $2=期望的错误片段 其余=install 的参数
  local what=$1 pat=$2 out; shift 2
  out=$(psl-update install "$@" 2>&1) && fail "$what：竟然成功了：$out"
  echo "$out" | grep -q "$pat" || fail "$what：错误信息不对：$out"
  [ "$($B get ACTIVE)" != 1 ] && [ "$($B get SLOT1_STATE)" = empty ] || fail "$what：失败后 bootstate 不对：$(cat /run/psl/meta/bootstate | tr '\n' ' ')"
  [ ! -e /run/psl/update ] || fail "$what：留下了工作目录"
}
# —— 没装公钥：未签名的包可以装（警告）
out=$(psl-update install --no-activate unsigned.tar 2>&1) || fail "未签名 + 没有公钥：$out"
echo "$out" | grep -q "没有公钥，更新包的来源没有校验" || fail "没有警告：$out"
[ "$($B get SLOT1_STATE)" = new ] && [ -z "$($B get ACTIVE)" ] || fail "--no-activate 之后：$(tr '\n' ' ' < /run/psl/meta/bootstate)"
psl-update activate 1 > /dev/null && [ "$($B get ACTIVE)" = 1 ] || fail activate
$B setm ACTIVE=0
# —— 装了公钥之后
cp pub.pem /etc/psl/update-keys/test.pem 2>/dev/null || { mkdir -p /etc/psl/update-keys; cp pub.pem /etc/psl/update-keys/test.pem; }
exp_fail "未签名" "没有签名，而这台设备装了更新公钥" unsigned.tar
exp_fail "别人的密钥签的" "签名校验失败" wrongkey.tar
exp_fail "签名后改过 manifest" "签名校验失败" tampered.tar
exp_fail "别的设备的包" "更新包是给 some-other-device 的" compat.tar
exp_fail "要求更新的 initramfs" "要求 initramfs 接口版本 7，这台设备的 initramfs 是 1" needapi.tar
exp_fail "镜像被改" "回读的 SHA-256 与 manifest 不符" badimg.tar
exp_fail "不是更新包" "没有 rootfs.img" /usr/lib/psl/image-info
losetup -d $LR; rm -f root1.img; truncate -s 8192 root1.img; LR2=$(losetup -f --show root1.img); sed -i "s#^OTHER_ROOT_DEV=.*#OTHER_ROOT_DEV=$LR2#" /run/psl/state
exp_fail "镜像比分区大" "比槽的分区" signed.tar
losetup -d $LR2; truncate -s 32M root1.img; LR=$(losetup -f --show root1.img); sed -i "s#^OTHER_ROOT_DEV=.*#OTHER_ROOT_DEV=$LR#" /run/psl/state
# —— 正常安装：从标准输入读（流式），签名有效
out=$(psl-update install - < signed.tar 2>&1) || fail "签名的包安装失败：$out"
echo "$out" | grep -q "签名有效" || fail "没有报告签名有效：$out"
[ "$($B get ACTIVE)" = 1 ] && [ "$($B get SLOT1_STATE)" = new ] && [ "$($B get SLOT1_VERSION)" = 9.9.9-test ] && [ "$($B get SLOT1_ROOTHASH)" = "$(sed -n 's/^root_hash=//p' new.info)" ] || fail "安装后的 bootstate：$(tr '\n' ' ' < /run/psl/meta/bootstate)"
[ "$(head -c $(stat -c %s new.img) $LR | sha256sum)" = "$(sha256sum < new.img)" ] || fail "槽里的内容与镜像不同"
# —— 新槽的 var：新镜像的初始内容 + 当前 /var（不带缓存）+ 白名单里的 /etc 改动
mkdir -p m; mount $LV m || fail "挂不上新 var"
[ "$(cat m/lib/newpkg/state)" = "from new image" ] && [ "$(cat m/lib/mydata/file)" = keep-me ] && [ ! -e m/cache/junk/big ] && [ -e m/.psl-seeded ] || { ls -R m | head -40; umount m; fail "新 var 的内容"; }
NU=m/lib/overlays/etc/upper
[ "$(cat $NU/hostname)" = myhost ] && [ "$(cat $NU/ssh/ssh_host_ed25519_key)" = secret ] && [ -f $NU/psl/update-keys/test.pem ] && [ ! -e $NU/issue ] && [ -d m/lib/overlays/etc/work ] || { find $NU | head; umount m; fail "/etc 白名单"; }
umount m
# —— boot-ok：回退过来的启动（默认槽是 1，这次跑的是 0）→ 默认槽改回 0
out=$(psl-update boot-ok 2>&1) && [ "$($B get ACTIVE)" = 0 ] && [ "$($B get SLOT0_STATE)" = good ] && [ "$($B get SLOT0_ATTEMPTS)" = 0 ] || fail "boot-ok：$out $(tr '\n' ' ' < /run/psl/meta/bootstate)"
# —— 防降级：序号比正在运行的镜像小的包被拒绝；--allow-downgrade 可以强制；SEQ 被改成非数字的（没签名的环境里）也拒绝
exp_fail "旧包（序号 $((SEQ - 1))）" "拒绝降级：更新包的发布序号是 $((SEQ - 1))，这台设备已经确认过 $SEQ" older.tar
out=$(psl-update install --no-activate --allow-downgrade older.tar 2>&1) || fail "--allow-downgrade：$out"
echo "$out" | grep -q "按 --allow-downgrade 继续" && [ "$($B get SLOT1_SEQ)" = $((SEQ - 1)) ] && [ "$($B get SLOT1_VERSION)" = 9.9.8-old ] || fail "--allow-downgrade 之后：$out"
# boot-ok 把下限抬到正在运行的镜像的序号；psl_meta 里记的下限更高时（装过更新的版本又回退了）以它为准
[ "$($B get MIN_SEQ)" = "$SEQ" ] || fail "boot-ok 没有记下 MIN_SEQ：$(tr '\n' ' ' < /run/psl/meta/bootstate)"
$B setm MIN_SEQ=$((SEQ + 3))
exp_fail "序号等于运行中的镜像、但低于 psl_meta 的下限" "这台设备已经确认过 $((SEQ + 3))" signed.tar
out=$(psl-update install --no-activate newer.tar 2>&1) && [ "$($B get SLOT1_SEQ)" = $((SEQ + 5)) ] || fail "序号更高的包：$out"
psl-update boot-ok > /dev/null 2>&1; [ "$($B get MIN_SEQ)" = $((SEQ + 3)) ] || fail "boot-ok 不应降低 MIN_SEQ：$($B get MIN_SEQ)"
psl-update status 2>&1 | grep -q "发布序号：运行中的镜像 $SEQ，防降级下限 $((SEQ + 3))" || fail "status 没有显示防降级下限"
$B setm MIN_SEQ=
# —— ETC_KEEP=all：/etc 的改动全部带过去
echo "ETC_KEEP=all" > /etc/psl/update.conf
psl-update install signed.tar > /dev/null 2>&1 || fail "ETC_KEEP=all 安装"
mount $LV m && [ "$(cat $NU/issue)" = stale ] && [ "$(cat $NU/hostname)" = myhost ] || { umount m; fail "ETC_KEEP=all"; }
umount m
psl-update status > status.out 2>&1; grep -q "槽 1：new" status.out && grep -q "版本 9.9.9-test" status.out || { cat status.out; fail status; }
# —— 可写的开发根上拒绝安装
sed -i 's/^ROOT_MODE=.*/ROOT_MODE=rw/' /run/psl/state
out=$(psl-update install signed.tar 2>&1) && fail "rw 根上竟然能装"; echo "$out" | grep -q "可写的开发根" || fail "rw 根：$out"
rm -rf /etc/psl/update-keys/test.pem /etc/psl/update.conf $U /var/lib/mydata /var/cache/junk
echo "updtest: 全部通过"
Z
chmod 755 $M/tmp/updtest
if [ -n "$EVM" ]; then defer "$D_UPD"; cp $M/tmp/updtest "$EVM/ctl/updtest"; printf '%s\n' "$D_UPD" > "$EVM/ctl/desc-updtest"
else chk "$D_UPD" C /tmp/updtest; fi

echo "== A3 / 图形会话：仓库包和预装的本地包"
chk "图形会话的仓库包都在（sway、wayland、libglvnd、mesa、vulkan-icd-loader、vulkan-swrast、openxr、foot、grim）" C pacman -Q sway wayland libglvnd mesa vulkan-icd-loader vulkan-swrast openxr foot grim
chk "本地包已安装，版本与 local-packages.txt 里的文件一致（android-headers、libhybris、psl-hybris、monado-pico、psl-compositor）" C /bin/bash -c 'while read -r n s p; do case "$n" in ""|"#"*) continue;; esac; f=${p##*/}; v=$(pacman -Q "$n" | cut -d" " -f2) || exit 1; case "$f" in "$n-$v-"*) ;; *) echo "$n: 装的是 $v，清单是 $f"; exit 1;; esac; done < /dev/stdin' < /src/local-packages.txt
chk "本地包的文件都在（pacman -Qk），全部包的依赖都满足（pacman -Dk）" C /bin/bash -c 'pacman -Qk android-headers libhybris psl-hybris monado-pico psl-compositor >/dev/null && pacman -Dk'
chk "libhybris 和垫片能被动态链接器解析（EGL 封装依赖 wayland、libglvnd）" C /bin/bash -c 'for f in /usr/lib/libhybris-common.so.1 /usr/lib/libpsl-bionic-compat.so /usr/bin/monado-service /usr/bin/sway; do ldd $f | grep -q "not found" && { echo "$f:"; ldd $f | grep "not found"; exit 1; }; done; test -x /usr/bin/hybris-run -a -x /usr/bin/psl-android-mount -a -x /usr/bin/psl-android-container'
chk "seatd 只是依赖，没有启用；合成器单元随 multi-user 启动；psl 用户 linger；OpenXR 运行时指向 Monado" C /bin/bash -c '! systemctl is-enabled seatd.service 2>/dev/null | grep -qx enabled && test -L /usr/lib/systemd/system/multi-user.target.wants/psl-compositor.service -a -e /var/lib/systemd/linger/psl -a -e /usr/lib/tmpfiles.d/psl-compositor.conf && grep -q monado /etc/xdg/openxr/1/active_runtime.json'
chk "默认用户 psl 是 UID 1000，在 wheel 和 video 组里（video：没有 ACL 的 /dev 上合成器靠组权限打开 DRM 设备）" C /bin/bash -c '[ "$(id -u psl)" = 1000 ] && id -nG psl | tr " " "\n" | grep -qx wheel && id -nG psl | tr " " "\n" | grep -qx video && [ -d /home/psl ]'
# 说明文字里的“”是中文引号，不是写错的 shell 引号
# shellcheck disable=SC1111
chk "合成器的两个单元（psl-compositor 包自带）都有“有 DRM 设备才启动”的条件，排在 psl-devnodes 之后；stageA 没有再叠 drop-in" C /bin/bash -c 'for u in psl-compositor psl-compositor-vt; do f=/usr/lib/systemd/system/$u.service; grep -q "^ConditionPathExistsGlob=/sys/class/drm/card" $f && grep -q "^After=.*psl-devnodes.service" $f && [ ! -e $f.d ] || exit 1; done'
chk "Android 容器和挂载单元装了但没有启用（没有原厂分区时不该自启动）" C /bin/bash -c 'for u in psl-android-mount psl-android-container; do systemctl cat $u.service >/dev/null || exit 1; [ "$(systemctl is-enabled $u.service 2>/dev/null)" != enabled ] || exit 1; done'
echo "== 只读根变体（erofs）"
E=/out/psl-rootfs-aarch64.erofs
(cd /out && grep psl-rootfs-aarch64.erofs SHA256SUMS | sha256sum -c --quiet -) && ok "erofs SHA256SUMS 校验" || bad "erofs SHA256SUMS 校验"
mkdir -p $M/run/e && cp $E $M/run/e/r.erofs
chk "fsck.erofs（rootfs 自带的 erofs-utils）"  C fsck.erofs /run/e/r.erofs
if [ -n "$EVM" ]; then
  defer "${D_EROFS/@N@/…}"; cp /out/tree.sha256 "$EVM/ctl/tree.sha256"; printf '%s\n' "$D_EROFS" > "$EVM/ctl/desc-erofs"
elif mkdir -p /mnt/e && mount -t erofs -o loop,ro $E /mnt/e 2>/dev/null; then
  (cd /mnt/e && find . -xdev -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum) > /tmp/erofs.sha256
  chk "${D_EROFS/@N@/$(wc -l < /tmp/erofs.sha256)}" diff -q /tmp/erofs.sha256 /out/tree.sha256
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
chk "pacman -Sy 之后 pacman -Q 没有任何警告（每个列出的仓库都同步上了）" C /bin/bash -c '! pacman -Q 2>&1 | grep -q "^warning"'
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
# PSL_NSPAWN_NET：Builder VM 里（builder/job.sh）容器和虚拟机共用网络命名空间（docker 的容器有自己的），设成 --private-network：
# 否则被测系统的 sshd 抢不到 22 端口（虚拟机自己的 sshd 占着），它的 networkd 还会去管虚拟机的网卡
timeout 180 systemd-nspawn -q --register=no --keep-unit ${PSL_NSPAWN_NET:-} --uuid=$(tr -d - < /proc/sys/kernel/random/uuid) -D $M \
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
# 设备虚拟机的启动包：要用 rootfs 自己的 busybox，所以在卸载 $M 之前打
if [ -n "$EVM" ]; then bash /src/in-container/erofs-vm-pack.sh "$EVM" "$M" /kern || bad "设备虚拟机启动包（erofs-vm-pack.sh）"; fi
umount $M
echo "== 结果: PASS=$PASS FAIL=$FAIL${EVM:+ DEFER=$DEFER}"
[ $FAIL = 0 ]
