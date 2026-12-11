#!/bin/bash
# 在 debian 容器里用 qemu-system-aarch64（virt，TCG）跑 initramfs 场景测试。由 test/run-tests.sh 调用。
#   /a : out/qemu-assets   /k : out/test-kernel   /i : out/initramfs   /logs : logs/qemu
# 用法：qemu-tests.sh [测试名]
set -uo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq >/dev/null; apt-get install -y -qq --no-install-recommends qemu-system-arm python3 >/dev/null
echo "qemu: $(qemu-system-aarch64 --version | head -1)"
ONLY=${1:-}
PASS=0; FAIL=0; W=/tmp/q; mkdir -p $W /logs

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
add_drive() {
  local n f=$1 opt=
  case "$f" in *@4k) f=${f%@4k}; opt=",logical_block_size=4096,physical_block_size=4096";; esac
  n=$(echo "$drive_args" | grep -o -- '-device' | wc -l)
  drive_args="$drive_args -drive file=/a/$f,format=raw,if=none,id=d$n,snapshot=on -device virtio-blk-pci,drive=d$n,romfile=$opt"
}
QEMU=(qemu-system-aarch64 -M virt -cpu max -smp 4 -m 2048 -accel tcg,thread=multi -display none -serial stdio -monitor none -nic none -no-reboot -kernel /k/Image)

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
  cat /a/vendor_ramdisk.cpio.lz4 /i/psl-initramfs.cpio.lz4 > $W/rd
  [ "$extra" != - ] && cat /a/$extra >> $W/rd
  if [ "$bcfg" != - ]; then mkbootconfig $W/rd "$bcfg" $W/rd.bc; mv $W/rd.bc $W/rd; cmd="$cmd bootconfig"; fi
  echo "=== $name: $cmd"
  t0=$(date +%s)
  if [ -f $W/input.$name ]; then
    rm -f $W/fifo; mkfifo $W/fifo
    ( sleep "${INPUT_DELAY:-25}"; cat $W/input.$name; exec sleep 3600 ) > $W/fifo &
    feeder=$!
    timeout $to "${QEMU[@]}" -initrd $W/rd -append "$cmd" $drive_args < $W/fifo > /logs/$name.log 2>&1
    rc=$?
    pkill -P $feeder 2>/dev/null; kill $feeder 2>/dev/null; wait $feeder 2>/dev/null
  else
    timeout $to "${QEMU[@]}" -initrd $W/rd -append "$cmd" $drive_args < /dev/null > /logs/$name.log 2>&1
    rc=$?
  fi
  dt=$(( $(date +%s) - t0 ))
  tr -d '\r' < /logs/$name.log > $W/l; mv $W/l /logs/$name.log
  ok=1
  for re in "${must[@]}"; do grep -qE -- "$re" /logs/$name.log || { echo "   缺少: $re"; ok=0; }; done
  for re in "${mustnot[@]}"; do grep -qE -- "$re" /logs/$name.log && { echo "   不应出现: $re"; ok=0; }; done
  [ $rc = 124 ] && { echo "   超时（${to}s）"; ok=0; }
  if [ $ok = 1 ]; then echo "PASS: $name（${dt}s，qemu rc=$rc）"; PASS=$((PASS+1)); else echo "FAIL: $name（${dt}s，qemu rc=$rc），日志 logs/qemu/$name.log"; FAIL=$((FAIL+1)); fi
  grep -E "^psl-init:|PSL-BOOTTEST|FAKE-ANDROID|SHELL-" /logs/$name.log | awk '!seen[$0]++' | sed 's/^/   | /' | head -70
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
  'PSL-BOOTTEST home-dir=psl:700' \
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
  'PSL-BOOTTEST state: BLOCKDEV_LOCKED=6\+[0-9]+' 'PSL-BOOTTEST state: META=mounted' 'PSL-BOOTTEST state: FIRMWARE_PATH=/run/psl/firmware' \
  'PSL-BOOTTEST meta=.*ATTEMPTS=0' 'PSL-BOOTTEST meta=.*BOOT_COUNT=1' 'logs=boot-1.log' \
  'PSL-BOOTTEST swap=/dev/zram0' 'pstore=enabled' 'journal-dirs=1' 'pacmandb=[1-9][0-9]+ pacman-q=[1-9][0-9]+' \
  'PSL-BOOTTEST gadget=active udc=dummy_udc.0 usb0=usb0 ttyGS0=active' 'PSL-BOOTTEST net: usb0=.*configured.* addr=172.16.42.1/24' 'PSL-BOOTTEST done' -- \
  'PSL-BOOTTEST modules=.*\bdummy\b ' 'PSL-BOOTTEST modules=.*\bact_gact\b' "$NOFAIL" 'Kernel panic' "$NO_ANDROID_LEAK" "can't create /proc/sys/kernel/hotplug" \
  'Timed out waiting for device' 'Dependency failed for' "$SHELLERR" "$UNITERR"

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

# D1（诊断，只在点名时运行）：同一个 rootfs 在不同内核变体上看 systemd 的 .device 单元是否正常
#   KDIR=out/test-kernel-{base,fhandle,devtmpfs} run-tests.sh D1-device-units
run_test D1-device-units 600 "$BASE psl.modules=none psl.root=label:pslroot" - - disk-usb.img -- 'PSL-BOOTTEST done' -- 'Kernel panic'

echo "== QEMU 结果: PASS=$PASS FAIL=$FAIL"
[ $FAIL = 0 ]
