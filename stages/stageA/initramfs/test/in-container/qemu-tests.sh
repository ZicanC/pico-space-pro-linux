#!/bin/bash
# 用 qemu-system-aarch64（virt）跑 initramfs 场景测试。由 test/run-tests.sh 调用。两种运行方式：
#   docker 后端：在 debian 容器里，TCG（-cpu max）。/a : out/qemu-assets   /k : out/test-kernel   /i : out/initramfs   /logs : logs/qemu
#   原生（M5.8，PSL_QEMU_NATIVE=1）：直接在 Mac 上，用 Homebrew 的 qemu-system-aarch64；目录由 QA QK QI QLOGS 给出；
#     PSL_QEMU_ACCEL=hvf（默认，-cpu host）或 tcg（-cpu max，和容器里一样，要确定性的时候用）
# 用法：qemu-tests.sh [测试名]
set -uo pipefail
A=${QA:-/a} K=${QK:-/k} I=${QI:-/i} LOGS=${QLOGS:-/logs}
ACCEL=${PSL_QEMU_ACCEL:-tcg}
if [ "${PSL_QEMU_NATIVE:-0}" = 1 ]; then
  # macOS：GNU coreutils（timeout、dd 的 iflag=skip_bytes、cp --sparse）放在 PATH 最前面；C 区域设置（和容器一样：
  # 判据里的中文正则按字节匹配）
  for d in /opt/homebrew/opt/coreutils/libexec/gnubin /usr/local/opt/coreutils/libexec/gnubin; do [ -d $d ] && PATH=$d:$PATH; done
  export PATH LC_ALL=C
  command -v timeout >/dev/null && dd --version >/dev/null 2>&1 || { echo "需要 GNU coreutils（brew install coreutils）"; exit 2; }
  W=$(mktemp -d "${TMPDIR:-/tmp}/psl-qemu.XXXXXX"); trap 'rm -rf "$W"' EXIT
else
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq >/dev/null; apt-get install -y -qq --no-install-recommends qemu-system-arm python3 >/dev/null
  W=/tmp/q
fi
echo "qemu: $(qemu-system-aarch64 --version | head -1)，加速 $ACCEL"
ONLY=${1:-}
PASS=0; FAIL=0; mkdir -p $W $LOGS

mkbootconfig() {  # $1=输入 initrd $2=bootconfig 文本 $3=输出（内核 Documentation/admin-guide/bootconfig.rst 的格式）
  python3 - "$1" "$2" "$3" <<'P'
import sys,struct
rd=open(sys.argv[1],'rb').read(); bc=sys.argv[2].encode()+b'\0'
bc+=b'\0'*((-len(bc))%4)
open(sys.argv[3],'wb').write(rd+bc+struct.pack('<II',len(bc),sum(bc)&0xffffffff)+b'#BOOTCONFIG\n')
P
}
drive_args=""
# 磁盘名后缀 @4k：以 4096 字节逻辑扇区挂载
# 磁盘名前缀 rw:：$W 下的可写工作盘，写入跨启动保留（多次启动的 A/B 场景）；其余是 /a 下的素材，snapshot=on（不改素材）
add_drive() {
  local n f=$1 opt= src="file=$A/$1,format=raw,if=none,snapshot=on"
  case "$f" in *@4k) f=${f%@4k}; opt=",logical_block_size=4096,physical_block_size=4096"; src="file=$A/$f,format=raw,if=none,snapshot=on";; esac
  case "$f" in rw:*) src="file=$W/${f#rw:},format=raw,if=none,cache=unsafe";; esac
  n=$(echo "$drive_args" | grep -o -- '-device' | wc -l)
  drive_args="$drive_args -drive $src,id=d$n -device virtio-blk-pci,drive=d$n,romfile=$opt"
}
case "$ACCEL" in
  hvf) MACH=(-M "virt,gic-version=3" -cpu host -accel hvf) ;;
  tcg) MACH=(-M virt -cpu max -accel "tcg,thread=multi") ;;
  *) echo "PSL_QEMU_ACCEL 只能是 hvf 或 tcg"; exit 2 ;;
esac
QEMU=(qemu-system-aarch64 "${MACH[@]}" -smp 4 -m 2048 -display none -serial stdio -monitor none -nic none -no-reboot -kernel "$K/Image")

# run_test 名称 超时 "cmdline" "bootconfig|-" "额外 cpio|-" 磁盘... -- 必须出现的正则... -- 不能出现的正则...
# 控制台输入：若存在 $W/input.<名称>，在 INPUT_DELAY 秒后经 FIFO 喂给串口（qemu 退出后立即结束喂数据的进程）
run_test() {
  local name=$1 to=$2 cmd=$3 bcfg=$4 extra=$5; shift 5
  [ -n "$ONLY" ] && [ "$ONLY" != "$name" ] && return 0
  case "$name" in D*) [ "$ONLY" = "$name" ] || return 0;; esac   # D* 诊断场景只在点名时运行
  drive_args=""; while [ "$1" != "--" ]; do add_drive "$1"; shift; done; shift
  local must=() mustnot=() re ok rc t0 dt feeder
  while [ $# -gt 0 ] && [ "$1" != "--" ]; do must+=("$1"); shift; done; [ $# -gt 0 ] && shift
  mustnot=("$@")
  # 和真机一样：vendor_boot ramdisk 在前，init_boot（PSL）ramdisk 在后，直接拼接
  cat $A/vendor_ramdisk.cpio.lz4 $I/psl-initramfs.cpio.lz4 > $W/rd
  [ "$extra" != - ] && cat $A/$extra >> $W/rd
  if [ "$bcfg" != - ]; then mkbootconfig $W/rd "$bcfg" $W/rd.bc; mv $W/rd.bc $W/rd; cmd="$cmd bootconfig"; fi
  echo "=== $name: $cmd"
  t0=$(date +%s)
  if [ -f $W/input.$name ]; then
    rm -f $W/fifo; mkfifo $W/fifo
    ( sleep "${INPUT_DELAY:-25}"; cat $W/input.$name; exec sleep 3600 ) > $W/fifo &
    feeder=$!
    timeout $to "${QEMU[@]}" -initrd $W/rd -append "$cmd" $drive_args < $W/fifo > $LOGS/$name.log 2>&1
    rc=$?
    pkill -P $feeder 2>/dev/null; kill $feeder 2>/dev/null; wait $feeder 2>/dev/null
  else
    timeout $to "${QEMU[@]}" -initrd $W/rd -append "$cmd" $drive_args < /dev/null > $LOGS/$name.log 2>&1
    rc=$?
  fi
  dt=$(( $(date +%s) - t0 ))
  tr -d '\r' < $LOGS/$name.log > $W/l; mv $W/l $LOGS/$name.log
  ok=1
  for re in ${must[@]+"${must[@]}"}; do grep -qE -- "$re" $LOGS/$name.log || { echo "   缺少: $re"; ok=0; }; done
  for re in ${mustnot[@]+"${mustnot[@]}"}; do grep -qE -- "$re" $LOGS/$name.log && { echo "   不应出现: $re"; ok=0; }; done
  [ $rc = 124 ] && { echo "   超时（${to}s）"; ok=0; }
  if [ $ok = 1 ]; then echo "PASS: $name（${dt}s，qemu rc=$rc）"; PASS=$((PASS+1)); else echo "FAIL: $name（${dt}s，qemu rc=$rc），日志 logs/qemu/$name.log"; FAIL=$((FAIL+1)); fi
  grep -E "^psl-init:|PSL-BOOTTEST|FAKE-ANDROID|SHELL-" $LOGS/$name.log | awk '!seen[$0]++' | sed 's/^/   | /' | head -70
}

BASE="console=ttyAMA0 panic=-1"
EXPECT_MODS='PSL-BOOTTEST modules=.*\b8021q\b.*\bdummy_hcd\b.*\bgarp\b.*\bllc\b.*\blz4_compress\b.*\bmrp\b.*\bnls_utf8\b.*\bpsnap\b.*\bstp\b.*\bvirtio_blk\b.*\bzram\b.*\bzsmalloc\b'
NO_ANDROID_LEAK='FAKE-ANDROID'
CLEAN_HANDOFF='FAKE-ANDROID-INIT leftover=\[\]$'  # 交给原厂 init 时除 / 外没有任何挂载（否则 SwitchRoot 会 FATAL）
RUNNING='PSL-BOOTTEST state=running'          # 严格：没有任何失败的单元
NOFAIL='PSL-BOOTTEST failed:'
HEALTHY='PSL-BOOTTEST jobs: timeouts=0 depfail=0'
SHELLERR='(/init|/init_functions|/hooks/[a-z_]+): line [0-9]+:'
# systemd 对单元文件的任何诊断（未知键、解析失败…）和排序环：都说明 PSL 的配置有错
UNITERR='Found ordering cycle|\.(service|socket|target|mount|timer|path|swap|conf|network|link):[0-9]+: '

# T1：默认配置的完整路径——super 里的 vendor_dlkm/system_dlkm/vendor + psl_root0（rw）+ psl_home + psl_meta；
#     参数走 bootconfig（与 Android 一样）；另挂一块“固件盘”。blockdev_ro 应把 super、固件分区和整盘都锁成只读，
#     而 dm 映射出来的根照常可写；dummy_hcd 提供虚拟 UDC，rootfs 里的 USB 调试 gadget 应自动起来
run_test T1-super-lp 600 "$BASE" 'androidboot.slot_suffix = "_a"
psl.rootwait = 30' - disk-super.img disk-fw.img -- \
  'PSL-BOOTTEST home-dir=psl:700' 'PSL-BOOTTEST session: dri=0 compositor=inactive restarts=0 linger=yes user-manager=active seatd=inactive' 'Android 分区只读映射（不挂载）： system odm；super 里没有： system_ext product' \
  'PSL-BOOTTEST android-map: system_a=ro1,erofs odm_a=ro1,erofs system_ext_a=none product_a=none' \
  'devtmpfs=无，使用mdev' "slot_suffix='_a'" '模块阶段 stage1：成功 6，失败 1，blocklist 跳过 1' \
  'Virtual A/B 状态（misc）：none version=2 source_slot=0' '注意：super 里有 \*-cow 分区（system_a-cow）' 'psl_meta：第 1 次启动，Linux 尝试 1/3' \
  '模块阶段 system_dlkm：成功 5，失败 0，blocklist 跳过 1' '模块阶段 vendor_dlkm：成功 1，失败 0' \
  '根文件系统：lpx:psl_root0 → /dev/mapper/psl_root0（rw,noatime）' '/home：lpx:psl_home → /dev/mapper/psl_home' \
  'blockdev_ro：锁定 6 个分区、[0-9]+ 个整盘（([^）]* )?vda vdb( [^）]*)?）；保持可写： （无）$' \
  '只读挂载 modem → /vendor/firmware_mnt' '只读挂载 persist' '固件搜索目录：/run/psl/firmware（[1-9][0-9]* 个条目' \
  'PSL-BOOTTEST target=active' "$RUNNING" 'PSL-BOOTTEST pid1=systemd' "$EXPECT_MODS" 'PSL-BOOTTEST dev=tmpfs devnodes=active' \
  'mounts=/ /dev/mapper/psl_root0 ext4 rw;/vendor_dlkm /dev/mapper/vendor_dlkm_a ext4 ro;/system_dlkm /dev/mapper/system_dlkm_a erofs ro;/vendor /dev/mapper/vendor_a erofs ro;' \
  'PSL-BOOTTEST ro: vda=1 vda1\(super\)=1 vdb=1 vdb1\(abl_a\)=1 vdb2\(boot_a\)=1 vdb3\(persist\)=1 vdb4\(misc\)=1 vdb5\(modem_a\)=1' 'PSL-BOOTTEST rootdev-ro=0' \
  'PSL-BOOTTEST fw: path=/run/psl/firmware test=psl test firmware modem=psl modem image mac=Intf0MacAddress=00A0C6123456 ini=gEnableTest=1' \
  'PSL-BOOTTEST android-ro: persist=ext4 ro firmware_mnt=vfat ro persist-write=no' \
  'PSL-BOOTTEST units: devices=[0-9]* ttyAMA0-device=[a-z]* getty=active default=multi-user.target thermal=active hw=active dump=active' "$HEALTHY" \
  'PSL-BOOTTEST state: BLOCKDEV_LOCKED=6\+[0-9]+' 'PSL-BOOTTEST state: META=mounted' 'PSL-BOOTTEST state: INITRAMFS_API=1$' 'PSL-BOOTTEST state: FIRMWARE_PATH=/run/psl/firmware' \
  'PSL-BOOTTEST meta=.*ATTEMPTS=0' 'PSL-BOOTTEST meta=.*BOOT_COUNT=1' 'logs=boot-1.log' \
  'PSL-BOOTTEST zram-rerun: rc=0,0,0 devices=1->1 swaps=1 unit=active' 'PSL-BOOTTEST slot: SLOTTED=1 SLOT=0 ACTIVE=0 ROOT_MODE=rw VERITY_NAME= OTHER_ROOT_DEV=/dev/mapper/psl_root1 OTHER_VAR_DEV=/dev/mapper/psl_var1' \
  'PSL-BOOTTEST image=0\.[0-9.]+-[0-9]+ verity= bootok=active' 'PSL-BOOTTEST meta=.*SLOT0_STATE=good' \
  'PSL-BOOTTEST swap=/dev/zram0' 'pstore=enabled' 'journal-dirs=1' 'pacmandb=[1-9][0-9]+ pacman-q=[1-9][0-9]+' \
  'PSL-BOOTTEST gadget=active udc=dummy_udc.0 usb0=usb0 ttyGS0=active' 'PSL-BOOTTEST net: usb0=.*configured.* addr=172.16.42.1/24' 'PSL-BOOTTEST done' -- \
  'PSL-BOOTTEST modules=.*\bdummy\b ' 'PSL-BOOTTEST modules=.*\bact_gact\b' "$NOFAIL" 'Kernel panic' "$NO_ANDROID_LEAK" "can't create /proc/sys/kernel/hotplug" \
  'Timed out waiting for device' 'Dependency failed for' "$SHELLERR" "$UNITERR" 'psl-compositor.service: (Main process exited|Failed with result)'

# T2：U 盘式磁盘（卷标 pslroot，无分区表），没有 super；cmdline 覆盖候选。根所在的整盘不能被锁
# 参数值带双引号（内核允许 psl.root="..."）：/proc/cmdline 保留引号，initramfs 必须去掉
run_test T2-usb-label 600 "$BASE psl.root=\"label:pslroot\"" - - disk-usb.img -- \
  '没有 super 分区' '根文件系统：label:pslroot → /dev/vda' 'blockdev_ro：锁定 0 个分区' \
  'PSL-BOOTTEST ro: vda=0' 'PSL-BOOTTEST target=active' "$RUNNING" "$HEALTHY" 'PSL-BOOTTEST done' -- \
  '个整盘（([^）]* )?vda( [^）]*)?）' "$NOFAIL" 'Kernel panic' "$NO_ANDROID_LEAK" "$SHELLERR" "$UNITERR"

# T3：userdata 分区里的镜像文件，loop 挂载；镜像所在的宿主分区必须保持可写
run_test T3-userdata-file 600 "$BASE psl.root=file:/linux/rootfs.img@part:userdata psl.allow_android_host=1" - - disk-userdata.img -- \
  '镜像文件的宿主分区：/dev/vda1 是 Android 的分区，但 psl.allow_android_host=1' '根文件系统：file:/linux/rootfs.img@part:userdata → /dev/loop0' 'blockdev_ro：锁定 0 个分区、[0-9]+ 个整盘（[^）]*）；保持可写： userdata$' \
  'PSL-BOOTTEST mounts=/ /dev/loop0 ext4 rw' 'PSL-BOOTTEST ro: vda=0 vda1\(userdata\)=0' 'PSL-BOOTTEST target=active' "$RUNNING" 'PSL-BOOTTEST done' -- \
  "$NOFAIL" 'Kernel panic' "$NO_ANDROID_LEAK" "$UNITERR"

# T4：没有可用 rootfs（part:linux 存在但没有 systemd）→ 倒计时无人接手 → 清理后回到“Android”（伪 /init.android）。
#     原厂 init 必须拿到内核给的原始 argv（这里为空），且不能留下任何只读锁、dm、loop、mdev 守护进程
run_test T4-fallback-android 300 "$BASE psl.rootwait=3 psl.fallback-timeout=3" - fake-android.cpio.lz4 disk-norootfs.img -- \
  '不是可用的 rootfs' '3s 后回到 Android' '倒计时结束，无人接手' '回到 Android' "$CLEAN_HANDOFF" 'FAKE-ANDROID-INIT pid=1 self=/init argv=\[\]$' \
  'FAKE-ANDROID-INIT newroot_mounted=0 dm=0 loops_bound=0 mounts=[0-9]+ ro=00$' 'init_is_android=1 init_android_left=no mdev_running=no' -- \
  'Kernel panic' 'switch_root →' 'blockdev_ro：'

# T5：psl.boot=android 直接回 Android：不加载任何模块、不映射 super
run_test T5-boot-android 300 "$BASE psl.boot=android" - fake-android.cpio.lz4 disk-super.img -- \
  '回到 Android：psl.boot=android' "$CLEAN_HANDOFF" 'FAKE-ANDROID-INIT pid=1 self=/init argv=\[\]$' 'FAKE-ANDROID-INIT modules= *$' \
  'newroot_mounted=0 dm=0 loops_bound=0' 'init_is_android=1' -- '模块阶段' 'Kernel panic' 'blockdev_ro：' 'psl_meta：'

# T6：调试 shell（psl.boot=shell），在 shell 里执行命令，exit 后继续正常启动
printf 'echo SHELL-$((40+2)) $(wc -l < /run/psl/initramfs.log)\nexit\n' > $W/input.T6-debug-shell
run_test T6-debug-shell 600 "$BASE psl.boot=shell psl.root=label:pslroot" - - disk-usb.img -- \
  '调试 shell：psl.boot=shell' 'SHELL-42 [0-9]+' 'PSL-BOOTTEST target=active' 'PSL-BOOTTEST done' -- 'Kernel panic' '后回到 Android。按回车'

# T7：没有 /init.android 的纯 PSL ramdisk，找不到 rootfs → 直接进 shell（不倒计时、不重启）；这里在 shell 里 poweroff
printf 'echo SHELL-$((40+2)) fallback\npoweroff -f\n' > $W/input.T7-fallback-shell
INPUT_DELAY=20 run_test T7-fallback-shell 300 "$BASE psl.rootwait=2" - - disk-norootfs.img -- \
  '调试 shell：所有根文件系统候选都不可用' 'SHELL-42 fallback' -- 'Kernel panic' '后回到 Android。按回车' "$NO_ANDROID_LEAK"

# T8：参照 SteamOS 的只读根：erofs 根（psl_root1，dm 也只读）+ 本槽 var（psl_var1，ext4）+ /etc overlay + 共用 home
#     psl.rw_parts=s*：通配符只能给 case 用，不能先按 / 展开成 sbin sys（那样 super 会被锁上）
run_test T8-ro-root-overlay 600 "$BASE psl.root=lpx:psl_root1 psl.root_mode=ro psl.var=lpx:psl_var1 psl.rw_parts=s*" 'androidboot.slot_suffix = "_a"' - disk-super.img -- \
  'PSL-BOOTTEST home-dir=psl:700' \
  'blockdev_ro：锁定 0 个分区、1 个整盘（mtdblock0）；保持可写： super' \
  '不带 dm-verity 哈希树：不做完整性校验' 'PSL-BOOTTEST slot: SLOTTED=0 SLOT=0 ACTIVE=0 ROOT_MODE=ro VERITY_NAME= OTHER_ROOT_DEV= OTHER_VAR_DEV=' \
  '根文件系统：lpx:psl_root1 → /dev/mapper/psl_root1（ro,noatime）' '/var：lpx:psl_var1 → /dev/mapper/psl_var1' '/var 已用只读根里的初始内容填充' \
  '/etc overlay：upper 在 /var/lib/overlays/etc' '/home：lpx:psl_home → /dev/mapper/psl_home' \
  'PSL-BOOTTEST mounts=/ /dev/mapper/psl_root1 erofs ro' 'PSL-BOOTTEST rootdev-ro=1' 'PSL-BOOTTEST etc=overlay var=/dev/mapper/psl_var1,ext4 home=/dev/mapper/psl_home' \
  'PSL-BOOTTEST etc-write=ok upper=/var/lib/overlays/etc/upper/psl-overlay-test' 'PSL-BOOTTEST var-old-marker=present seeded=yes pacmandb=[1-9][0-9]+ pacman-q=[1-9][0-9]+' \
  'PSL-BOOTTEST target=active' "$RUNNING" "$HEALTHY" 'PSL-BOOTTEST done' -- "$NOFAIL" 'Kernel panic' "$NO_ANDROID_LEAK" '恢复出厂' "$SHELLERR" "$UNITERR"

# T9：同 T8，加 psl.factory_reset=var：只清 PSL 的 var，再重新填充
run_test T9-factory-reset 600 "$BASE psl.root=lpx:psl_root1 psl.root_mode=ro psl.var=lpx:psl_var1 psl.factory_reset=var" 'androidboot.slot_suffix = "_a"' - disk-super.img -- \
  '恢复出厂：清空 var（/dev/mapper/psl_var1）' 'PSL-BOOTTEST var-old-marker=absent seeded=yes' 'PSL-BOOTTEST etc=overlay' \
  'PSL-BOOTTEST target=active' 'PSL-BOOTTEST done' -- 'Kernel panic' "$NO_ANDROID_LEAK"

# T10：倒计时期间按回车取消，进 shell 调试，然后用 psl-android 回 Android
printf '\necho SHELL-$((40+2)) cancel\npsl-android\nexit\n' > $W/input.T10-countdown-cancel
INPUT_DELAY=14 run_test T10-countdown-cancel 300 "$BASE psl.rootwait=2 psl.fallback-timeout=40" - fake-android.cpio.lz4 disk-norootfs.img -- \
  '40s 后回到 Android' '有人接手，留在 initramfs' 'SHELL-42 cancel' '回到 Android：调试 shell 里执行了 psl-android' \
  "$CLEAN_HANDOFF" 'FAKE-ANDROID-INIT pid=1 self=/init argv=\[\]$' 'init_is_android=1' -- 'Kernel panic' '倒计时结束' 'blockdev_ro：'

# T11：misc 里 Android 的 Virtual A/B 消息是 MERGING → 不碰 super（不映射任何逻辑分区），直接回 Android
run_test T11-vab-merging 300 "$BASE" 'androidboot.slot_suffix = "_a"' fake-android.cpio.lz4 disk-super.img disk-fw-vab.img -- \
  'Virtual A/B 状态（misc）：merging version=2 source_slot=0' '回到 Android：Android 的 Virtual A/B 更新尚未合并' \
  "$CLEAN_HANDOFF" 'FAKE-ANDROID-INIT pid=1 self=/init argv=\[\]$' 'FAKE-ANDROID-INIT newroot_mounted=0 dm=0' -- 'psl_meta：' '模块阶段 system_dlkm' 'Kernel panic' 'blockdev_ro：'

# T12：psl_meta 里的一次性 NEXT_BOOT=android（Linux 里 psl-next-boot android 设置的）
run_test T12-next-boot-android 300 "$BASE psl.meta=lpx:psl_meta_next" 'androidboot.slot_suffix = "_a"' fake-android.cpio.lz4 disk-super.img -- \
  'psl_meta：一次性启动目标 NEXT_BOOT=android' '回到 Android：psl_meta 里的一次性 NEXT_BOOT=android' \
  "$CLEAN_HANDOFF" 'FAKE-ANDROID-INIT pid=1' 'FAKE-ANDROID-INIT newroot_mounted=0 dm=0' -- '模块阶段 system_dlkm' 'Kernel panic' 'blockdev_ro：'

# T13：连续 3 次没有启动成功 → 回 Android 一次并清零（防止无限重启：原厂 PANIC_ON_OOPS=y、PANIC_TIMEOUT=-1）
run_test T13-attempts-limit 300 "$BASE psl.meta=lpx:psl_meta_tries" 'androidboot.slot_suffix = "_a"' fake-android.cpio.lz4 disk-super.img -- \
  'Linux 已连续 3 次没有启动成功（上限 3）：这次回 Android，计数已清零' "$CLEAN_HANDOFF" 'FAKE-ANDROID-INIT pid=1' 'FAKE-ANDROID-INIT newroot_mounted=0 dm=0' -- \
  '模块阶段 system_dlkm' 'Kernel panic' 'blockdev_ro：'

# T14：super 里只有 OTA 残留的 *-cow 分区、没有 PSL 根：*-cow 只记日志（OTA 合并后会一直留着），
#      回 Android 的原因必须是“找不到根”，而不是 *-cow
run_test T14-super-cow 300 "$BASE psl.fallback-timeout=0" 'androidboot.slot_suffix = "_a"' fake-android.cpio.lz4 disk-super-cow.img -- \
  '注意：super 里有 \*-cow 分区（system_a-cow）' '回到 Android：没有任何根文件系统候选' "$CLEAN_HANDOFF" 'FAKE-ANDROID-INIT pid=1' 'FAKE-ANDROID-INIT newroot_mounted=0 dm=0' -- 'Kernel panic' 'blockdev_ro：' '回到 Android：super 里有'

# T15：插着充电器开机（ABL 以 androidboot.mode=charger 启动）→ 交给原厂 Android，不加载任何模块
run_test T15-charger-mode 300 "$BASE" 'androidboot.slot_suffix = "_a"
androidboot.mode = "charger"' fake-android.cpio.lz4 disk-super.img -- \
  '回到 Android：androidboot.mode=charger' "$CLEAN_HANDOFF" 'FAKE-ANDROID-INIT pid=1 self=/init argv=\[\]$' 'FAKE-ANDROID-INIT modules= *$' -- '模块阶段' 'Kernel panic' 'blockdev_ro：'

# T16：重放真机的有效 cmdline（vendor_boot cmdline + GKI 内置 CMDLINE，最后一个 console= 是 ttynull），并请求 shell：
#      没有可交互的控制台时 initramfs 必须跳过 shell 继续启动，绝不能卡住；日志只能经 kmsg 到串口
DEVCMD="console=ttyAMA0 video=vfb:640x400,bpp=32,memsize=3072000 nosoftlockup console=ttynull qcom_geni_serial.con_enabled=0 erofs.reserved_pages=64 bootconfig console=ttynull stack_depot_disable=on cgroup_disable=pressure kasan.stacktrace=off bootconfig panic=-1"
#      另外：带引号的多词列表（psl.modules_defer），以及非整数的数值设置（psl.key_window=1.5 曾会让 PID 1 退出 → panic 循环）
run_test T16-device-cmdline-ttynull 600 "$DEVCMD psl.boot=shell psl.root=label:pslroot psl.modules_defer=\"copro_reset copro_boot no_such_mod\" psl.key_window=1.5" - - disk-usb.img -- \
  'defer=copro_reset copro_boot no_such_mod' 'PSL_KEY_WINDOW=1.5 不是非负整数，改用默认值 2' \
  'psl-init: WARN: 没有可交互的控制台（console=ttynull0），也没开 psl.usb_debug：跳过 shell' 'psl-init: initrd_shell：.*控制台 ttynull0' '根文件系统：label:pslroot → /dev/vda' \
  'PSL-BOOTTEST target=active' 'PSL-BOOTTEST done' -- 'Kernel panic' "$SHELLERR"

# T17：4096 字节逻辑扇区（参照 Steam Frame 研究虚拟机按 4K 扇区挂载 UFS 镜像；高通 UFS 多为 4K 扇区）：
#      4K 扇区的 GPT、super 元数据、psl-tool 在 4K 设备上建 dm、4K 块的 ext4（psl_meta）都要正常；
#      linux 分区上没有 systemd → 回 Android，交接必须干净
run_test T17-4k-sectors 300 "$BASE psl.rootwait=2 psl.fallback-timeout=0" 'androidboot.slot_suffix = "_a"' fake-android.cpio.lz4 disk-4k.img@4k -- \
  'Virtual A/B 状态（misc）：none version=2 source_slot=0' 'psl_meta：第 1 次启动，Linux 尝试 1/3' '不是可用的 rootfs' \
  '回到 Android：所有根文件系统候选都不可用' "$CLEAN_HANDOFF" 'FAKE-ANDROID-INIT newroot_mounted=0 dm=0' 'FAKE-ANDROID-INIT vda_logical_block_size=4096' -- \
  'Kernel panic' "$SHELLERR" 'blockdev_ro：' 'psl_meta.*失败'

# ---------- A/B（README §11）：多次启动的场景，盘是 $W 下的可写副本，写入跨启动保留 ----------
#   seq_begin 名称            （只跑点名的场景时返回 1）
#   seq_boot 标签 超时 "cmdline" "bootconfig|-" "额外 cpio|-" 磁盘...      日志 $LOGS/<名称>.<标签>.log
#   seq_expect 标签 正则...   / seq_reject 标签 正则...                    seq_end
SEQ=; SEQ_OK=1; SEQ_T0=0; SEQ_N=0
seq_begin() {
  [ -n "$ONLY" ] && [ "$ONLY" != "$1" ] && return 1
  SEQ=$1; SEQ_OK=1; SEQ_N=0; SEQ_T0=$(date +%s); echo "=== $SEQ"; return 0
}
seq_boot() {
  local tag=$1 to=$2 cmd=$3 bcfg=$4 extra=$5 rc; shift 5
  drive_args=""; for d in "$@"; do add_drive "$d"; done
  cat $A/vendor_ramdisk.cpio.lz4 $I/psl-initramfs.cpio.lz4 > $W/rd
  [ "$extra" != - ] && cat $A/$extra >> $W/rd
  if [ "$bcfg" != - ]; then mkbootconfig $W/rd "$bcfg" $W/rd.bc; mv $W/rd.bc $W/rd; cmd="$cmd bootconfig"; fi
  echo "   --- $tag: $cmd"
  if [ -n "${SEQ_KILL_RE:-}" ]; then
    # 断电：串口日志里出现 SEQ_KILL_RE 之后 SEQ_KILL_DELAY 秒，kill -9 QEMU。客户机里还没交给虚拟盘的数据全部丢掉，
    # 已经交出去的留在盘文件里（工作盘是 cache=unsafe，宿主机没有崩溃）
    # （QEMU 直接放后台、自己计超时：容器里没有 pkill，隔着 timeout 杀不到 QEMU）
    local qpid killed=0 t1=$(( $(date +%s) + to ))
    "${QEMU[@]}" -initrd $W/rd -append "$cmd" $drive_args < /dev/null > $LOGS/$SEQ.$tag.log 2>&1 &
    qpid=$!
    while kill -0 $qpid 2>/dev/null; do
      if grep -qaE -- "$SEQ_KILL_RE" $LOGS/$SEQ.$tag.log; then sleep "${SEQ_KILL_DELAY:-1}"; kill -0 $qpid 2>/dev/null && kill -KILL $qpid && killed=1; break; fi
      [ "$(date +%s)" -ge $t1 ] && { kill -KILL $qpid; break; }
      sleep 0.3
    done
    wait $qpid 2>/dev/null; rc=$?
    if [ $killed = 1 ]; then echo "   $tag：出现「$SEQ_KILL_RE」后 ${SEQ_KILL_DELAY:-1}s 断电（kill -9 QEMU）"; rc=0
    else echo "   $tag：没等到断电点「$SEQ_KILL_RE」（qemu rc=$rc）"; SEQ_OK=0; fi
    SEQ_KILL_RE=; SEQ_KILL_DELAY=
  else
    timeout $to "${QEMU[@]}" -initrd $W/rd -append "$cmd" $drive_args < /dev/null > $LOGS/$SEQ.$tag.log 2>&1; rc=$?
  fi
  tr -d '\r' < $LOGS/$SEQ.$tag.log > $W/l; mv $W/l $LOGS/$SEQ.$tag.log
  SEQ_N=$((SEQ_N + 1))
  [ $rc = 124 ] && { echo "   $tag：超时（${to}s）"; SEQ_OK=0; }
  grep -E "^psl-init:|PSL-BOOTTEST (state|slot|image|carry|status|update|install|verify|bootok|activate|rollback|canary|meta|failed)|reboot: Restarting|FAKE-ANDROID|verity:.*corrupt|Kernel panic" $LOGS/$SEQ.$tag.log | awk '!seen[$0]++' | sed "s/^/   | $tag | /" | head -80
}
seq_expect() { local tag=$1 re; shift; for re in "$@"; do grep -qE -- "$re" $LOGS/$SEQ.$tag.log || { echo "   $tag 缺少: $re"; SEQ_OK=0; }; done; }
seq_reject() { local tag=$1 re; shift; for re in "$@"; do grep -qE -- "$re" $LOGS/$SEQ.$tag.log && { echo "   $tag 不应出现: $re"; SEQ_OK=0; }; done; return 0; }
seq_end() {
  local dt=$(( $(date +%s) - SEQ_T0 ))
  if [ $SEQ_OK = 1 ]; then echo "PASS: $SEQ（${dt}s，$SEQ_N 次启动）"; PASS=$((PASS+1)); else echo "FAIL: $SEQ（${dt}s，$SEQ_N 次启动），日志 logs/qemu/$SEQ.*.log"; FAIL=$((FAIL+1)); fi
  rm -f $W/ab.img
}
[ -f $A/ab.env ] && . $A/ab.env
AB_BC='androidboot.slot_suffix = "_a"'
ab_disk() { cp --sparse=always $A/disk-ab.img $W/ab.img; }
# 把槽 0 的镜像原样复制到槽 1（相当于两个槽装了同一个版本）
ab_dup_slot() { dd if=$W/ab.img of=$W/ab.img bs=1M iflag=skip_bytes,count_bytes oflag=seek_bytes skip=$ROOT0_OFF seek=$ROOT1_OFF count=$V1_SIZE conv=notrunc,sparse status=none; }

# T18：完整的更新流程。启动 1（槽 0，v1，根在 dm-verity 上）：先试两个应该被拒绝的包（签名后改过 manifest、没有签名），
#      再装签名的 v2 → 写入槽 1、回读校验、准备 var、默认槽改成 1。启动 2：从槽 1（new）启动 v2，root hash 与记录一致，
#      /var 和白名单里的 /etc 改动带过来了，不在白名单的没带；启动成功后槽 1 变成 good
if seq_begin T18-ab-update; then
  ab_disk
  seq_boot b1 1500 "$BASE psltest=mark,status,install-vdc,install-vdd,install-vdb,status" "$AB_BC" - rw:ab.img bundle-v2.tar bundle-tampered.tar bundle-unsigned.tar
  seq_expect b1 'psl_meta：第 1 次启动，Linux 尝试 1/3（槽 0，good；默认槽 0' \
    "dm-verity：/dev/mapper/psl_root0 → /dev/mapper/psl_root0-verity（root hash $V1_ROOT_HASH，损坏时 eio）" \
    '根文件系统：lpx:psl_root0 → /dev/mapper/psl_root0-verity（ro,noatime），dm-verity' '/var：lpx:psl_var0 → /dev/mapper/psl_var0' \
    '另一个槽（1）：根 /dev/mapper/psl_root1，var /dev/mapper/psl_var1' '/etc overlay：upper 在 /var/lib/overlays/etc' \
    'PSL-BOOTTEST mounts=/ /dev/mapper/psl_root0-verity erofs ro' 'PSL-BOOTTEST rootdev-ro=1' "$RUNNING" "$HEALTHY" \
    'PSL-BOOTTEST slot: SLOTTED=1 SLOT=0 ACTIVE=0 ROOT_MODE=ro VERITY_NAME=psl_root0-verity OTHER_ROOT_DEV=/dev/mapper/psl_root1 OTHER_VAR_DEV=/dev/mapper/psl_var1' \
    "PSL-BOOTTEST image=$V1_VERSION verity=V bootok=active" 'PSL-BOOTTEST status: dm-verity：已启用，没有发现损坏' \
    'PSL-BOOTTEST update: .*签名校验失败' 'PSL-BOOTTEST install-vdc rc=1' \
    'PSL-BOOTTEST update: .*没有签名，而这台设备装了更新公钥' 'PSL-BOOTTEST install-vdd rc=1' \
    'PSL-BOOTTEST update: psl-update: 签名有效' 'PSL-BOOTTEST update: psl-update: 回读校验' \
    "PSL-BOOTTEST update: psl-update: 完成：槽 1 装好了 $V1_VERSION\+v2，已设为默认槽" 'PSL-BOOTTEST install-vdb rc=0' \
    "PSL-BOOTTEST status: 槽 1：new，未成功的启动 0 次，版本 $V1_VERSION\+v2" 'PSL-BOOTTEST status: 默认槽：1' \
    "PSL-BOOTTEST meta=.*SLOT0_STATE=good.*SLOT1_STATE=new.*SLOT1_ROOTHASH=$V2_ROOT_HASH.*ACTIVE=1" \
    "PSL-BOOTTEST status: 发布序号：运行中的镜像 $V1_SEQ，防降级下限 $V1_SEQ" 'PSL-BOOTTEST status: initramfs：.*，接口版本 1$' "PSL-BOOTTEST meta=.*MIN_SEQ=$V1_SEQ( |\$)" "PSL-BOOTTEST status: 槽 1：new.*（序号 $((V1_SEQ + 1))）" 'PSL-BOOTTEST done'
  seq_reject b1 "$NOFAIL" 'Kernel panic' "$NO_ANDROID_LEAK" "$SHELLERR" "$UNITERR" 'verity:.*corrupt'
  seq_boot b2 900 "$BASE psltest=status" "$AB_BC" - rw:ab.img
  seq_expect b2 'psl_meta：第 2 次启动，Linux 尝试 1/3（槽 1，new；默认槽 1' \
    "dm-verity：/dev/mapper/psl_root1 → /dev/mapper/psl_root1-verity（root hash $V2_ROOT_HASH，与 psl_meta 的记录一致" \
    '根文件系统：lpx:psl_root1 → /dev/mapper/psl_root1-verity（ro,noatime），dm-verity' '/var：lpx:psl_var1 → /dev/mapper/psl_var1' \
    '另一个槽（0）：根 /dev/mapper/psl_root0，var /dev/mapper/psl_var0' \
    'PSL-BOOTTEST slot: SLOTTED=1 SLOT=1 ACTIVE=1 ROOT_MODE=ro VERITY_NAME=psl_root1-verity OTHER_ROOT_DEV=/dev/mapper/psl_root0' \
    "PSL-BOOTTEST image=$V1_VERSION\+v2 verity=V bootok=active" 'PSL-BOOTTEST carry: keep=kept drop=absent var=marker' \
    'PSL-BOOTTEST var-old-marker=present seeded=yes' 'PSL-BOOTTEST etc=overlay var=/dev/mapper/psl_var1,ext4' "$RUNNING" "$HEALTHY" \
    "PSL-BOOTTEST status: 槽 1：good，未成功的启动 0 次，版本 $V1_VERSION\+v2" 'PSL-BOOTTEST status: 槽 0：good' \
    'PSL-BOOTTEST meta=.*SLOT1_STATE=good' 'PSL-BOOTTEST meta=.*SLOT1_ATTEMPTS=0' 'PSL-BOOTTEST meta=.*ACTIVE=1' \
    "PSL-BOOTTEST status: 发布序号：运行中的镜像 $((V1_SEQ + 1))，防降级下限 $((V1_SEQ + 1))" "PSL-BOOTTEST meta=.*MIN_SEQ=$((V1_SEQ + 1))( |\$)" 'PSL-BOOTTEST done'
  seq_reject b2 "$NOFAIL" 'Kernel panic' "$NO_ANDROID_LEAK" "$SHELLERR" "$UNITERR" 'verity:.*corrupt' '回退：'
  # machine-id 在白名单里：更新前后必须是同一个
  m1=$(sed -n 's/.*PSL-BOOTTEST image=.* mid=\([0-9a-f]\{32\}\)$/\1/p' $LOGS/$SEQ.b1.log | head -1); m2=$(sed -n 's/.*PSL-BOOTTEST image=.* mid=\([0-9a-f]\{32\}\)$/\1/p' $LOGS/$SEQ.b2.log | head -1)
  [ -n "$m1" ] && [ "$m1" = "$m2" ] || { echo "   machine-id 更新前后不同：$m1 / $m2"; SEQ_OK=0; }
  seq_end
fi

# T19：新槽启动失败 → 自动回退。默认槽 1 是新装的（new），槽 0 是好的。前两次启动用 psl.init=/usr/bin/false 让 PID 1 立刻退出
#      （内核 panic → 重启），上限设成 2。第三次启动：槽 1 试满 → 标成 bad → 回到槽 0；启动成功后默认槽改回 0
if seq_begin T19-ab-rollback; then
  ab_disk; ab_dup_slot
  C="$BASE psl.meta=lpx:psl_meta_new1 psl.max_attempts=2"
  seq_boot b1 300 "$C psl.init=/usr/bin/false" "$AB_BC" - rw:ab.img
  seq_expect b1 'psl_meta：第 1 次启动，Linux 尝试 1/2（槽 1，new；默认槽 1' '根文件系统：lpx:psl_root1 → /dev/mapper/psl_root1-verity' 'switch_root → lpx:psl_root1' 'Kernel panic'
  seq_boot b2 300 "$C psl.init=/usr/bin/false" "$AB_BC" - rw:ab.img
  seq_expect b2 'psl_meta：第 2 次启动，Linux 尝试 2/2（槽 1，new；默认槽 1' 'switch_root → lpx:psl_root1' 'Kernel panic'
  seq_boot b3 900 "$C psltest=status,activate-1" "$AB_BC" - rw:ab.img
  seq_expect b3 'PSL-BOOTTEST activate: .*槽 1 的状态是 bad，不能设为默认槽' 'PSL-BOOTTEST activate-1 rc=1' '槽 1（新装的）已连续 2 次没有启动成功（上限 2）：标记为 bad' '回退：默认槽 1 不可启动（bad），这次用槽 0' \
    'psl_meta：第 3 次启动，Linux 尝试 1/2（槽 0，good；默认槽 1' '根文件系统：lpx:psl_root0 → /dev/mapper/psl_root0-verity' '/var：lpx:psl_var0 → /dev/mapper/psl_var0' \
    'PSL-BOOTTEST slot: SLOTTED=1 SLOT=0 ACTIVE=1 ROOT_MODE=ro VERITY_NAME=psl_root0-verity' "$RUNNING" \
    'PSL-BOOTTEST status: 默认槽：0' 'PSL-BOOTTEST status: 槽 1：bad.*上次被跳过的原因 attempts' 'PSL-BOOTTEST status: 槽 0：good，未成功的启动 0 次' \
    'PSL-BOOTTEST meta=.*SLOT1_STATE=bad' 'PSL-BOOTTEST meta=.*ACTIVE=0' 'PSL-BOOTTEST done'
  seq_reject b3 "$NOFAIL" 'Kernel panic' "$NO_ANDROID_LEAK" "$SHELLERR" "$UNITERR"
  seq_end
fi

# T20：dm-verity 发现损坏 → 同一次启动里换槽。两个槽都是好的（同一个镜像），槽 0 的第 0 块里改一个字节
#      （erofs 自己不用这块的前 1024 字节，所以只有 verity 会发现）：verity 表能建，挂载时读第 0 块失败 → 槽 0 记为不可用 →
#      当场改用槽 1，不用再重启；启动成功后默认槽改成 1
if seq_begin T20-ab-verity-corrupt; then
  ab_disk; ab_dup_slot
  printf '\377' | dd of=$W/ab.img bs=1 seek=$((ROOT0_OFF + 16)) conv=notrunc status=none
  seq_boot b1 900 "$BASE psl.meta=lpx:psl_meta_ab2 psl.rootwait=2 psltest=status" "$AB_BC" - rw:ab.img
  seq_expect b1 'dm-verity：/dev/mapper/psl_root0 → /dev/mapper/psl_root0-verity' 'verity: .*data block 0 is corrupted' \
    'lpx:psl_root0（/dev/mapper/psl_root0-verity）挂不上（dm-verity 发现损坏时就是这样' '槽 0 的根不可用（root-unusable）' \
    '回退：默认槽 0 不可启动' '改用槽 1' '根文件系统：lpx:psl_root1 → /dev/mapper/psl_root1-verity（ro,noatime），dm-verity' \
    'PSL-BOOTTEST slot: SLOTTED=1 SLOT=1 ACTIVE=0 ROOT_MODE=ro VERITY_NAME=psl_root1-verity OTHER_ROOT_DEV=/dev/mapper/psl_root0' \
    'verity=V bootok=active' "$RUNNING" 'PSL-BOOTTEST status: 默认槽：1' 'PSL-BOOTTEST status: 槽 0：good，未成功的启动 3 次.*原因 root-unusable' \
    'PSL-BOOTTEST meta=.*SLOT0_ATTEMPTS=3' 'PSL-BOOTTEST meta=.*ACTIVE=1' 'PSL-BOOTTEST done'
  seq_reject b1 "$NOFAIL" 'Kernel panic' "$NO_ANDROID_LEAK" "$SHELLERR" "$UNITERR"
  seq_end
fi

# T21：两个槽都不能用 → 回 Android，交接必须干净（dm-linear、dm-verity 都要拆掉）。
#      槽 0 在 psl_meta 里记录的 root hash 和镜像头里的不一样（镜像被换过或写错了），槽 1 是 bad
run_test T21-ab-none-android 300 "$BASE psl.meta=lpx:psl_meta_badhash psl.rootwait=2 psl.fallback-timeout=0" "$AB_BC" fake-android.cpio.lz4 disk-ab.img -- \
  '槽 0 的 root hash 与 psl_meta 记录的不符（镜像头 [0-9a-f]{64}，记录 0{64}）' '槽 0 的根不可用（root-unusable）' \
  '回到 Android：所有根文件系统候选都不可用' "$CLEAN_HANDOFF" 'FAKE-ANDROID-INIT pid=1 self=/init argv=\[\]$' 'FAKE-ANDROID-INIT newroot_mounted=0 dm=0' -- \
  'Kernel panic' "$SHELLERR" 'blockdev_ro：' 'switch_root →' '改用槽 1'

# T22：更新中途断电（README §11.12）。同一块盘连着四次启动：
#   b1 写槽 1 写到一半（更新包只喂了前 64 MiB）时断电；b2 再装，这次在准备槽 1 的 var 做到一半时断电；
#   每次断电后都必须：照常从槽 0 启动（psl_var0、psl_meta 的 ext4 日志由 initramfs 的 fsck 回放）、槽 1 是 empty、默认槽没变；
#   b3 完整地再装一次；b4 从槽 1 启动新系统
if seq_begin T22-ab-powercut; then
  ab_disk
  SEQ_KILL_RE='PSL-BOOTTEST install-stalled'; SEQ_KILL_DELAY=2
  seq_boot b1 1500 "$BASE psltest=installcut-vdb" "$AB_BC" - rw:ab.img bundle-v2.tar
  seq_expect b1 'psl_meta：第 1 次启动，Linux 尝试 1/3（槽 0，good；默认槽 0' 'PSL-BOOTTEST update: psl-update: 目标：槽 1' 'PSL-BOOTTEST update: psl-update: 读更新包并写入槽 1'
  seq_reject b1 '回读校验' 'PSL-BOOTTEST done'
  # 断电点是注入的停顿点（psltest=installvarcut：准备槽 1 的 var 做到一半、在第一个 rsync 处停住打标记），不看客户机快慢。
  # 原来是“出现「准备槽 1 的 var」后 0.5s 断电”，按 Docker 时代的 TCG 定的；HVF 下 0.5s 内就装完了，槽 1 成了默认槽
  SEQ_KILL_RE='PSL-BOOTTEST update: PSL-BOOTTEST var-stalled'; SEQ_KILL_DELAY=1
  seq_boot b2 1500 "$BASE psltest=status,installvarcut-vdb" "$AB_BC" - rw:ab.img bundle-v2.tar
  seq_expect b2 'psl_meta：第 2 次启动，Linux 尝试 1/3（槽 0，good；默认槽 0' '根文件系统：lpx:psl_root0 → /dev/mapper/psl_root0-verity（ro,noatime），dm-verity' \
    '/var：lpx:psl_var0 → /dev/mapper/psl_var0' "PSL-BOOTTEST image=$V1_VERSION verity=V bootok=active" "$RUNNING" "$HEALTHY" \
    'PSL-BOOTTEST status: 默认槽：0' 'PSL-BOOTTEST status: 槽 0：good，未成功的启动 0 次' 'PSL-BOOTTEST status: 槽 1：empty' 'PSL-BOOTTEST update: psl-update: 回读校验'
  seq_reject b2 '完成：槽 1' 'PSL-BOOTTEST done' "$NOFAIL" 'Kernel panic' "$NO_ANDROID_LEAK" "$SHELLERR" "$UNITERR" 'verity:.*corrupt'
  seq_boot b3 1500 "$BASE psltest=mark,status,install-vdb,status" "$AB_BC" - rw:ab.img bundle-v2.tar
  seq_expect b3 'psl_meta：第 3 次启动，Linux 尝试 1/3（槽 0，good；默认槽 0' "PSL-BOOTTEST image=$V1_VERSION verity=V bootok=active" "$RUNNING" "$HEALTHY" \
    'PSL-BOOTTEST status: 槽 1：empty' "PSL-BOOTTEST update: psl-update: 完成：槽 1 装好了 $V1_VERSION\+v2，已设为默认槽" 'PSL-BOOTTEST install-vdb rc=0' \
    'PSL-BOOTTEST status: 槽 1：new' 'PSL-BOOTTEST status: 默认槽：1' 'PSL-BOOTTEST done'
  seq_reject b3 "$NOFAIL" 'Kernel panic' "$NO_ANDROID_LEAK" "$SHELLERR" "$UNITERR" 'verity:.*corrupt'
  seq_boot b4 900 "$BASE psltest=status" "$AB_BC" - rw:ab.img
  seq_expect b4 'psl_meta：第 4 次启动，Linux 尝试 1/3（槽 1，new；默认槽 1' '根文件系统：lpx:psl_root1 → /dev/mapper/psl_root1-verity（ro,noatime），dm-verity' \
    "PSL-BOOTTEST image=$V1_VERSION\+v2 verity=V bootok=active" 'PSL-BOOTTEST carry: keep=kept drop=absent var=marker' "$RUNNING" "$HEALTHY" \
    'PSL-BOOTTEST status: 槽 1：good' 'PSL-BOOTTEST status: 槽 0：good' 'PSL-BOOTTEST done'
  seq_reject b4 "$NOFAIL" 'Kernel panic' "$NO_ANDROID_LEAK" "$SHELLERR" "$UNITERR" 'verity:.*corrupt' '回退：'
  seq_end
fi

# T23：防降级。psl_meta 里记的下限（MIN_SEQ=99）比更新包的序号高：拒绝，槽 1 保持 empty、默认槽不变；
#      同一个包加 --allow-downgrade 可以装。（boot-ok 把 MIN_SEQ 抬到正在运行的镜像的序号，见 T18 的两次启动）
if seq_begin T23-ab-downgrade; then
  ab_disk
  seq_boot b1 1500 "$BASE psl.meta=lpx:psl_meta_minseq psltest=status,install-vdb,status,installdg-vdb,status" "$AB_BC" - rw:ab.img bundle-v2.tar
  seq_expect b1 "PSL-BOOTTEST status: 发布序号：运行中的镜像 $V1_SEQ，防降级下限 99" "$RUNNING" \
    "PSL-BOOTTEST update: .*拒绝降级：更新包的发布序号是 $((V1_SEQ + 1))，这台设备已经确认过 99.*槽 1 保持 empty，默认槽没有变" 'PSL-BOOTTEST install-vdb rc=1' \
    'PSL-BOOTTEST status: 槽 1：empty' \
    "PSL-BOOTTEST update: psl-update: 警告：更新包的发布序号（$((V1_SEQ + 1))）比设备已确认过的（99）旧，按 --allow-downgrade 继续" \
    "PSL-BOOTTEST update: psl-update: 完成：槽 1 装好了 $V1_VERSION\+v2" 'PSL-BOOTTEST installdg-vdb rc=0' \
    "PSL-BOOTTEST status: 槽 1：new.*（序号 $((V1_SEQ + 1))）" 'PSL-BOOTTEST meta=.*MIN_SEQ=99( |$)' 'PSL-BOOTTEST done'
  seq_reject b1 "$NOFAIL" 'Kernel panic' "$SHELLERR" "$UNITERR"
  seq_end
fi

# 两个槽装同一个镜像，然后把槽 0 里 canary 文件中间的一个字节改掉：启动过程不读这个文件，
# 坏块要等测试点名去读（psltest=canary）或通读（verify）时才被 dm-verity 发现
ab_canary() { ab_disk; ab_dup_slot; printf '\377' | dd of=$W/ab.img bs=1 seek=$((ROOT0_OFF + CANARY_OFF)) conv=notrunc status=none; }

# T24：运行中才发现损坏时，psl.verity_mode 的三种处理。
#   b1 eio（默认）：读坏块返回 I/O 错误，状态 V→C；psl-update verify 报告损坏；boot-ok 拒绝登记启动成功
#   b2 restart：内核立刻重启      b3 panic：内核 panic
if seq_begin T24-ab-verity-modes; then
  ab_canary
  C="$BASE psl.meta=lpx:psl_meta_ab2"
  seq_boot b1 900 "$C psltest=status,canary,verify,bootok,status" "$AB_BC" - rw:ab.img
  seq_expect b1 "dm-verity：/dev/mapper/psl_root0 → /dev/mapper/psl_root0-verity（root hash $V1_ROOT_HASH，损坏时 eio）" "$RUNNING" \
    'PSL-BOOTTEST image=.* verity=V bootok=active' 'PSL-BOOTTEST status: dm-verity：已启用，没有发现损坏' \
    'PSL-BOOTTEST canary: reading \(verity=V\)' 'verity: .*data block [0-9]+ is corrupted' 'PSL-BOOTTEST canary rc=1 content=differs verity=C' \
    'PSL-BOOTTEST verify: .*发现损坏的块' 'PSL-BOOTTEST verify rc=1 verity=C' \
    'PSL-BOOTTEST bootok: .*dm-verity 在槽 0 上发现了损坏的块：不登记启动成功' 'PSL-BOOTTEST bootok rc=1' \
    'PSL-BOOTTEST status: dm-verity：已启用，发现过损坏的块' 'PSL-BOOTTEST done'
  seq_reject b1 'Kernel panic' 'reboot: Restarting' "$SHELLERR" "$UNITERR"
  seq_boot b2 900 "$C psl.verity_mode=restart psltest=canary" "$AB_BC" - rw:ab.img
  seq_expect b2 '损坏时 restart）' "$RUNNING" 'PSL-BOOTTEST canary: reading \(verity=V\)' 'verity: .*data block [0-9]+ is corrupted' 'reboot: Restarting system'
  seq_reject b2 'PSL-BOOTTEST canary rc=' 'PSL-BOOTTEST done' 'Kernel panic'
  seq_boot b3 900 "$C psl.verity_mode=panic psltest=canary" "$AB_BC" - rw:ab.img
  seq_expect b3 '损坏时 panic）' "$RUNNING" 'PSL-BOOTTEST canary: reading \(verity=V\)' 'verity: .*data block [0-9]+ is corrupted' 'Kernel panic - not syncing: dm-verity device corrupted'
  seq_reject b3 'PSL-BOOTTEST canary rc=' 'PSL-BOOTTEST done'
  seq_end
fi

# T25：psl.verity 的三个取值。
#   b1 off：镜像带哈希树也不建 dm-verity，根直接挂在分区上；canary 被改了也读得出来（内容不对，没人发现）
#   b2 auto（默认）+ 镜像不带 verity 头（头那一块被清零）+ psl_meta 没记 root hash：不校验，照常启动
#   b3 require + 同一个不带头的镜像：槽 0 不可用，同一次启动里改用槽 1（带头，经 dm-verity）
if seq_begin T25-ab-verity-switch; then
  ab_canary
  seq_boot b1 900 "$BASE psl.meta=lpx:psl_meta_ab2 psl.verity=off psltest=status,canary" "$AB_BC" - rw:ab.img
  seq_expect b1 '根文件系统：lpx:psl_root0 → /dev/mapper/psl_root0（ro,noatime）$' 'PSL-BOOTTEST slot: SLOTTED=1 SLOT=0 ACTIVE=0 ROOT_MODE=ro VERITY_NAME= OTHER_ROOT_DEV=/dev/mapper/psl_root1' \
    'PSL-BOOTTEST mounts=/ /dev/mapper/psl_root0 erofs ro' 'PSL-BOOTTEST status: dm-verity：没有启用' 'PSL-BOOTTEST canary rc=0 content=differs verity=$' "$RUNNING" 'PSL-BOOTTEST done'
  seq_reject b1 'psl-init: dm-verity：' 'verity:.*corrupt' "$NOFAIL" 'Kernel panic' "$SHELLERR" "$UNITERR"
  dd if=/dev/zero of=$W/ab.img bs=1 count=4096 seek=$((ROOT0_OFF + V1_DATA_SIZE)) conv=notrunc status=none
  seq_boot b2 900 "$BASE psltest=status" "$AB_BC" - rw:ab.img
  seq_expect b2 '根（/dev/mapper/psl_root0）不带 dm-verity 哈希树：不做完整性校验' '根文件系统：lpx:psl_root0 → /dev/mapper/psl_root0（ro,noatime）$' \
    'PSL-BOOTTEST status: dm-verity：没有启用' "$RUNNING" 'PSL-BOOTTEST done'
  seq_reject b2 "$NOFAIL" 'Kernel panic' "$SHELLERR" "$UNITERR"
  seq_boot b3 900 "$BASE psl.meta=lpx:psl_meta_ab2 psl.verity=require psl.rootwait=2 psltest=status" "$AB_BC" - rw:ab.img
  seq_expect b3 '根（/dev/mapper/psl_root0）不带可用的 dm-verity 哈希树，但这里要求校验（psl.verity=require）' '槽 0 的根不可用（root-unusable）' '改用槽 1' \
    '根文件系统：lpx:psl_root1 → /dev/mapper/psl_root1-verity（ro,noatime），dm-verity' 'PSL-BOOTTEST image=.* verity=V bootok=active' "$RUNNING" \
    'PSL-BOOTTEST status: 默认槽：1' 'PSL-BOOTTEST done'
  seq_reject b3 "$NOFAIL" 'Kernel panic' "$SHELLERR" "$UNITERR"
  seq_end
fi

# T26：psl-update activate / rollback。两个槽都是好的：b1 在槽 0 上 rollback（= activate 另一个槽）→ b2 从槽 1 启动，
#      再 activate 0 改回来。槽号不对的被拒绝；状态是 bad 的槽不能设为默认槽（T19 的第三次启动）
if seq_begin T26-ab-activate; then
  ab_disk; ab_dup_slot
  C="$BASE psl.meta=lpx:psl_meta_ab2"
  seq_boot b1 900 "$C psltest=status,activate-9,rollback,status" "$AB_BC" - rw:ab.img
  seq_expect b1 'psl_meta：第 1 次启动，Linux 尝试 1/3（槽 0，good；默认槽 0' "$RUNNING" 'PSL-BOOTTEST activate: .*槽号只能是 0 或 1' 'PSL-BOOTTEST activate-9 rc=1' \
    'PSL-BOOTTEST rollback: psl-update: 默认槽：1（good）。重启后生效' 'PSL-BOOTTEST rollback rc=0' 'PSL-BOOTTEST status: 默认槽：1' 'PSL-BOOTTEST meta=.*ACTIVE=1' 'PSL-BOOTTEST done'
  seq_reject b1 "$NOFAIL" 'Kernel panic' "$SHELLERR" "$UNITERR"
  seq_boot b2 900 "$C psltest=status,activate-0,status" "$AB_BC" - rw:ab.img
  seq_expect b2 'psl_meta：第 2 次启动，Linux 尝试 1/3（槽 1，good；默认槽 1' '根文件系统：lpx:psl_root1 → /dev/mapper/psl_root1-verity（ro,noatime），dm-verity' "$RUNNING" \
    'PSL-BOOTTEST activate: psl-update: 默认槽：0（good）。重启后生效' 'PSL-BOOTTEST activate-0 rc=0' 'PSL-BOOTTEST meta=.*ACTIVE=0' 'PSL-BOOTTEST done'
  seq_reject b2 "$NOFAIL" 'Kernel panic' "$SHELLERR" "$UNITERR" '回退：'
  seq_end
fi

# T27：psl-tool veritymap 的设备级测试（建表、与 veritysetup 的表逐字段比较、通读、坏块 → 状态 C、root hash 不对、拒绝普通文件）。
#      Docker 的内核没有 DM_VERITY，容器里的 psl-tool 测试跳过了这 6 项；这里在测试内核上、在启动好的系统里跑同一份脚本
run_test T27-verity-device 900 "$BASE psl.root=label:pslroot psltest=veritytool" - - disk-usb.img -- \
  'PSL-BOOTTEST vt: PASS: veritymap：建出只读的 dm-verity 设备' 'PSL-BOOTTEST vt: PASS: dm 表与 veritysetup open 建的一致' \
  'PSL-BOOTTEST vt: PASS: 经 dm-verity 挂载 erofs，通读全部数据块，状态 V' 'PSL-BOOTTEST vt: PASS: 数据块被改：没坏的块照常读，坏块返回 I/O 错误，状态 C' \
  'PSL-BOOTTEST vt: PASS: root hash 不对' 'PSL-BOOTTEST vt: PASS: veritymap 拒绝普通文件' \
  'PSL-BOOTTEST vt: == veritymap 设备测试: PASS=6 FAIL=0' "$RUNNING" 'PSL-BOOTTEST done' -- 'PSL-BOOTTEST vt: FAIL' 'Kernel panic' "$SHELLERR"

# D1（诊断，只在点名时运行）：同一个 rootfs 在不同内核变体上看 systemd 的 .device 单元是否正常
#   KDIR=out/test-kernel-{base,fhandle,devtmpfs} run-tests.sh D1-device-units
run_test D1-device-units 600 "$BASE psl.modules=none psl.root=label:pslroot" - - disk-usb.img -- 'PSL-BOOTTEST done' -- 'Kernel panic'

echo "== QEMU 结果: PASS=$PASS FAIL=$FAIL"
[ $FAIL = 0 ]
