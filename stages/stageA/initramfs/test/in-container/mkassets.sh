#!/bin/bash
# 在 psl-alarm-host 容器（--privileged）里生成 QEMU 测试素材。由 test/make-assets.sh 调用。
#   在 PSL rootfs 的 chroot 里运行。/kern : 测试内核输出   /rootfs : out/rootfs   /out : out/qemu-assets
set -euo pipefail
log() { printf '[assets %s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
O=/out; mkdir -p $O; rm -rf $O/tree; T=$O/tree; mkdir -p $T

# 在 PSL rootfs 的 chroot 里运行（由 make-assets.sh 安排），lpmake/mkfs.erofs/sfdisk 都来自锁定的包
command -v lpmake mkfs.erofs >/dev/null

KREL=$(cat /kern/kernelrelease); MD=/kern/mods/lib/modules/$KREL
kofile() { find $MD -name "$1.ko" | head -1; }
# 模块及其全部依赖（按内核的 modules.dep），这样伪分区里的模块集合是自洽的（例如 zram 需要 lz4_compress）
with_deps() {
  local m rel d out=" "
  for m in "$@"; do
    rel=$(cd $MD && find . -name "$m.ko" | sed 's#^\./##')
    for d in $(grep "^$rel:" $MD/modules.dep | cut -d: -f2-); do out="$out$(basename $d .ko) "; done
    out="$out$m "
  done
  echo $out | tr ' ' '\n' | awk 'NF && !s[$0]++' | tr '\n' ' '
}
# 生成 Android 风格的 modules.dep：$1=目标目录 $2=本分区前缀 $3=“模块:前缀”映射文件；按内核真实依赖
gen_dep() {
  dir=$1; map=$2
  : > $dir/modules.dep
  while read -r m pfx; do
    rel=$(cd $MD && find . -name "$m.ko" | sed 's#^\./##')
    deps=$(grep "^$rel:" $MD/modules.dep | cut -d: -f2-)
    line="$pfx/$m.ko:"
    for d in $deps; do b=$(basename $d .ko); dp=$(awk -v b=$b '$1==b{print $2}' $map); line="$line $dp/$b.ko"; done
    echo "$line" >> $dir/modules.dep
  done < $map
}

log "伪 vendor_boot ramdisk（第一阶段模块，路径 /lib/modules）"
VR=$T/vendor_ramdisk/lib/modules; mkdir -p $VR
VRMODS=$(with_deps virtio_blk zsmalloc zram nls_utf8 dummy dummy_hcd)
for m in $VRMODS; do cp $(kofile $m) $VR/; done
printf '%s /lib/modules\n' $VRMODS > $T/vr.map
gen_dep $VR $T/vr.map
printf '%s\n' virtio_blk.ko zram.ko dummy.ko missing_mod.ko virtio_blk.ko dummy_hcd.ko > $VR/modules.load
echo "softdep virtio_blk pre: nls_utf8" > $VR/modules.softdep
printf '# test\nblocklist dummy\n' > $VR/modules.blocklist
(cd $T/vendor_ramdisk && find . -mindepth 1 -printf '%P\n' | LC_ALL=C sort | bsdtar --format=newc --uid 0 --gid 0 -cf - -T -) | lz4 -l -9 -f -q - $O/vendor_ramdisk.cpio.lz4

log "伪 system_dlkm（erofs，路径 /system/lib/modules）/ vendor_dlkm（ext4，路径 /vendor/lib/modules）/ vendor（erofs）"
SD=$T/system_dlkm/lib/modules; VD=$T/vendor_dlkm/lib/modules; mkdir -p $SD $VD $T/vendor/firmware
for m in llc stp garp mrp psnap act_gact; do cp $(kofile $m) $SD/; done
printf '%s /system/lib/modules\n' llc stp garp mrp psnap act_gact > $T/sd.map
gen_dep $SD $T/sd.map; : > $SD/modules.load
cp $(kofile 8021q) $VD/
{ cat $T/sd.map; echo "8021q /vendor/lib/modules"; } > $T/vd.map
gen_dep $VD $T/vd.map                                  # 和原厂一样，vendor_dlkm 的 modules.dep 也列出 /system/lib/modules/...
printf '8021q.ko\n8021q.ko\n' > $VD/modules.load
echo "blocklist not-present" > $VD/modules.blocklist
echo "blocklist act-gact" > $VD/system_dlkm.modules.blocklist     # 测试 '-' 与 '_' 的等价
echo "psl test firmware" > $T/vendor/firmware/psl-test.fw
# 和原厂 vendor 一样：firmware_mnt 等挂载点目录，以及指向 /mnt/vendor/persist、/vendor/etc 的绝对软链接
mkdir -p $T/vendor/firmware_mnt $T/vendor/soccp_firmware $T/vendor/etc/wifi/test $T/vendor/firmware/wlan/qca_cld/test
echo "gEnableTest=1" > $T/vendor/etc/wifi/test/WCNSS_qcom_cfg.ini
ln -s /mnt/vendor/persist/test/wlan_mac.bin $T/vendor/firmware/wlan/qca_cld/test/wlan_mac.bin
ln -s /vendor/etc/wifi/test/WCNSS_qcom_cfg.ini $T/vendor/firmware/wlan/qca_cld/test/WCNSS_qcom_cfg.ini
mkfs.erofs --quiet -T0 $O/system_dlkm.img $T/system_dlkm
mkfs.erofs --quiet -T0 $O/vendor.img $T/vendor
# Android 的 system、odm（内容无所谓，只看 initramfs 把它们映射成只读设备；system_ext、product 故意不放）
mkdir -p $T/sysroot/system/etc $T/odmroot/etc; echo "ro.build.version.sdk=36" > $T/sysroot/system/build.prop; echo psl-test-odm > $T/odmroot/etc/marker
mkfs.erofs --quiet -T0 $O/system.img $T/sysroot; mkfs.erofs --quiet -T0 $O/odm.img $T/odmroot
mkfs.ext4 -q -F -b 4096 -L vendor_dlkm -d $T/vendor_dlkm $O/vendor_dlkm.img 16M

log "测试用 rootfs 副本（注入 psl-boottest.service）"
cp --sparse=always /rootfs/psl-rootfs-aarch64.ext4 $O/rootfs-test.ext4
mkdir -p /mnt/r; mount -o loop $O/rootfs-test.ext4 /mnt/r
cat > /mnt/r/etc/systemd/system/psl-boottest.service <<'U'
[Unit]
Description=PSL QEMU boot test
[Service]
Type=idle
StandardOutput=journal+console
ExecStart=/usr/lib/psl/boottest
[Install]
WantedBy=multi-user.target
U
cat > /mnt/r/usr/lib/psl/boottest <<'U'
#!/bin/bash
# 每一行同时以 notice 级别写进 kmsg：console=ttynull（T16）时只有 kmsg 能到串口
exec > >(while IFS= read -r l; do echo "$l"; echo "<5>$l" > /dev/kmsg; done) 2>&1
LOGGER=$!
st=$(timeout 240 systemctl is-system-running --wait)
echo "PSL-BOOTTEST state=$st"
systemctl --failed --no-legend --plain | sed 's/^/PSL-BOOTTEST failed: /'
echo "PSL-BOOTTEST target=$(systemctl is-active multi-user.target)"
echo "PSL-BOOTTEST pid1=$(cat /proc/1/comm) kernel=$(uname -r)"
echo "PSL-BOOTTEST dev=$(stat -f -c %T /dev) devnodes=$(systemctl is-active psl-devnodes.service) vda=$(ls /dev/vd* 2>/dev/null | tr '\n' ' ')"
echo "PSL-BOOTTEST modules=$(cut -d' ' -f1 /proc/modules | sort | tr '\n' ' ')"
echo "PSL-BOOTTEST mounts=$(for m in / /vendor_dlkm /system_dlkm /vendor; do findmnt -rn -o TARGET,SOURCE,FSTYPE,OPTIONS -M $m 2>/dev/null | cut -d, -f1; done | tr '\n' ';')"
echo "PSL-BOOTTEST fwpath=$(cat /sys/module/firmware_class/parameters/path 2>/dev/null)"
echo "PSL-BOOTTEST ro: $(for b in /sys/class/block/vd*; do n=$(sed -n 's/^PARTNAME=//p' $b/uevent); printf '%s ' "${b##*/}${n:+($n)}=$(cat $b/ro)"; done)"
echo "PSL-BOOTTEST etc=$(findmnt -rn -o FSTYPE -M /etc) var=$(findmnt -rn -o SOURCE,FSTYPE -M /var | tr ' ' ,) home=$(findmnt -rn -o SOURCE -M /home)"
if echo psl > /etc/psl-overlay-test 2>/dev/null; then echo "PSL-BOOTTEST etc-write=ok upper=$(ls /var/lib/overlays/etc/upper/psl-overlay-test 2>/dev/null)"; else echo "PSL-BOOTTEST etc-write=fail"; fi
echo "PSL-BOOTTEST swap=$(swapon --noheadings --show=NAME 2>/dev/null | tr '\n' ' ') pstore=$(systemctl is-enabled systemd-pstore.service 2>/dev/null) journal-dirs=$(ls -d /var/log/journal/*/ 2>/dev/null | wc -l) wpa=$(systemctl cat wpa_supplicant@.service >/dev/null 2>&1 && echo yes || echo no)"
# 回归：zram-swap 重复执行（再 start 一次、重启服务、模拟“设了 disksize 但没成为交换”的半途状态后再 start）
if grep -q zram /proc/swaps; then
  z0=$(ls -d /sys/block/zram* | wc -l); /usr/lib/psl/zram-swap start >/dev/null 2>&1; r1=$?; systemctl restart psl-zram.service; r2=$?
  /usr/lib/psl/zram-swap stop; echo 64M > /sys/block/zram0/disksize; /usr/lib/psl/zram-swap start >/dev/null 2>&1; r3=$?
  echo "PSL-BOOTTEST zram-rerun: rc=$r1,$r2,$r3 devices=$z0->$(ls -d /sys/block/zram* | wc -l) swaps=$(grep -c zram /proc/swaps) unit=$(systemctl is-active psl-zram.service)"
fi
echo "PSL-BOOTTEST var-old-marker=$([ -e /var/old-marker ] && echo present || echo absent) seeded=$([ -e /var/.psl-seeded ] && echo yes || echo no) pacmandb=$(ls /usr/lib/psl/pacman/local 2>/dev/null | wc -l) pacman-q=$(pacman -Q 2>/dev/null | wc -l)"
echo "PSL-BOOTTEST session: dri=$(ls /dev/dri/card* 2>/dev/null | wc -l) compositor=$(systemctl is-active psl-compositor.service) restarts=$(systemctl show -p NRestarts --value psl-compositor.service) linger=$([ -e /var/lib/systemd/linger/psl ] && echo yes || echo no) user-manager=$(systemctl is-active user@1000.service) seatd=$(systemctl is-active seatd.service)"
echo "PSL-BOOTTEST android-map: $(for d in system_a odm_a system_ext_a product_a; do b=/dev/mapper/$d; if [ -b $b ]; then printf '%s=ro%s,%s ' $d "$(blockdev --getro $b)" "$(blkid -o value -s TYPE $b)"; else printf '%s=none ' $d; fi; done)"
echo "PSL-BOOTTEST home-dir=$(stat -c %U:%a /home/psl 2>/dev/null)"
echo "PSL-BOOTTEST rootdev-ro=$(cat /sys/dev/block/$(findmnt -rn -o MAJ:MIN -M /)/ro 2>/dev/null)"
F=/run/psl/firmware
echo "PSL-BOOTTEST fw: path=$(cat /sys/module/firmware_class/parameters/path 2>/dev/null) test=$(cat $F/psl-test.fw 2>/dev/null) modem=$(cat $F/psl-modem.mdt 2>/dev/null) mac=$(cat $F/wlan/qca_cld/test/wlan_mac.bin 2>/dev/null) ini=$(cat $F/wlan/qca_cld/test/WCNSS_qcom_cfg.ini 2>/dev/null)"
echo "PSL-BOOTTEST android-ro: persist=$(findmnt -rn -o FSTYPE,OPTIONS -M /mnt/vendor/persist 2>/dev/null | cut -d, -f1) firmware_mnt=$(findmnt -rn -o FSTYPE,OPTIONS -M /vendor/firmware_mnt 2>/dev/null | cut -d, -f1) persist-write=$(touch /mnt/vendor/persist/x 2>/dev/null && echo yes || echo no)"
echo "PSL-BOOTTEST units: devices=$(systemctl list-units --type=device --all --no-legend 2>/dev/null | wc -l) ttyAMA0-device=$(systemctl is-active dev-ttyAMA0.device 2>/dev/null) getty=$(systemctl is-active serial-getty@ttyAMA0.service 2>/dev/null) default=$(systemctl get-default 2>/dev/null) thermal=$(systemctl is-active psl-thermal-guard.service) hw=$(systemctl is-active psl-hardware.target) dump=$(systemctl is-active psl-dump-info.service)"
echo "PSL-BOOTTEST udev: active=$(systemctl is-active systemd-udevd) ttyAMA0-tags=$(udevadm info -n /dev/ttyAMA0 2>/dev/null | grep -c 'E: TAGS=.*:systemd:') initialized=$(udevadm info /sys/class/tty/ttyAMA0 2>/dev/null | grep -c '^I:') dbfiles=$(ls /run/udev/data 2>/dev/null | wc -l) tagged=$(ls /run/udev/tags/systemd 2>/dev/null | wc -l)"
journalctl -b -u systemd-udevd -o cat 2>/dev/null | tail -6 | sed 's/^/PSL-BOOTTEST udevd: /'
echo "PSL-BOOTTEST net: usb0=$(networkctl status usb0 2>/dev/null | sed -n 's/^ *State: //p' | head -1) addr=$(ip -4 -br addr show usb0 2>/dev/null | awk '{print $3}')"
echo "PSL-BOOTTEST jobs: timeouts=$(journalctl -b -o cat 2>/dev/null | grep -c 'Timed out waiting for') depfail=$(journalctl -b -o cat 2>/dev/null | grep -c 'Dependency failed for') userspace=$(systemd-analyze time 2>/dev/null | sed -n 's/.*+ \([0-9.]*[a-z]*\) (userspace).*/\1/p')"
# A/B（README §11）：这次启动的槽、镜像版本、dm-verity 状态、更新后带过来的东西
echo "PSL-BOOTTEST slot: $(for k in SLOTTED SLOT ACTIVE ROOT_MODE VERITY_NAME OTHER_ROOT_DEV OTHER_VAR_DEV; do printf '%s ' "$(grep "^$k=" /run/psl/state)"; done)"
echo "PSL-BOOTTEST image=$(sed -n 's/^IMAGE_VERSION=//p' /usr/lib/psl/image-info) verity=$(n=$(sed -n 's/^VERITY_NAME=//p' /run/psl/state); [ -n "$n" ] && DM_DISABLE_UDEV=1 dmsetup status "$n" 2>/dev/null | cut -d' ' -f4) bootok=$(systemctl is-active psl-boot-success.service) mid=$(cat /etc/machine-id)"
echo "PSL-BOOTTEST carry: keep=$(cat /etc/psl/keepme 2>/dev/null) drop=$([ -e /etc/dropme.conf ] && echo present || echo absent) var=$(cat /var/lib/psl-ab-marker 2>/dev/null)"
# 测试计划：cmdline 的 psltest=步骤,步骤…
#   mark | status | install-<块设备名> | installdg-<块设备名>（--allow-downgrade）| installcut-<块设备名>（只喂前 64 MiB 就停住，等外面断电）
#   installvarcut-<块设备名>（准备新槽的 var 时停住，等外面断电：新 var 已经 mkfs、挂上、拷进新镜像自带的 /var，
#     第一个 rsync——把当前 /var 盖上去——换成只打标记、不返回的替身；psl-update 本身不改，它用调用者的 PATH）
#   verify | bootok | activate-<n> | rollback | canary（读一个平时没人读的文件：dm-verity 场景里它所在的块被改过）| veritytool
vs() { n=$(sed -n 's/^VERITY_NAME=//p' /run/psl/state); [ -n "$n" ] && DM_DISABLE_UDEV=1 dmsetup status "$n" 2>/dev/null | cut -d' ' -f4; }
TD=/usr/lib/psl/test
for step in $(tr ' ' '\n' < /proc/cmdline | sed -n 's/^psltest=//p' | tr ',' ' '); do
  case "$step" in
  mark) mkdir -p /etc/psl; echo kept > /etc/psl/keepme; echo dropped > /etc/dropme.conf; echo marker > /var/lib/psl-ab-marker;;
  status) psl-update status 2>&1 | sed -u 's/^/PSL-BOOTTEST status: /';;
  install-*) psl-update install "/dev/${step#install-}" 2>&1 | sed -u 's/^/PSL-BOOTTEST update: /'; echo "PSL-BOOTTEST $step rc=${PIPESTATUS[0]}";;
  installdg-*) psl-update install --allow-downgrade "/dev/${step#installdg-}" 2>&1 | sed -u 's/^/PSL-BOOTTEST update: /'; echo "PSL-BOOTTEST $step rc=${PIPESTATUS[0]}";;
  installcut-*) { head -c 67108864 "/dev/${step#installcut-}"; sleep 2; echo "PSL-BOOTTEST install-stalled" >&2; sleep 3600; } | psl-update install - 2>&1 | sed -u 's/^/PSL-BOOTTEST update: /';;
  installvarcut-*) mkdir -p /run/psltest-cut; printf '#!/bin/sh\necho "PSL-BOOTTEST var-stalled"\nexec sleep 3600\n' > /run/psltest-cut/rsync; chmod 755 /run/psltest-cut/rsync
    PATH=/run/psltest-cut:$PATH psl-update install "/dev/${step#installvarcut-}" 2>&1 | sed -u 's/^/PSL-BOOTTEST update: /';;
  verify) psl-update verify 2>&1 | sed -u 's/^/PSL-BOOTTEST verify: /'; echo "PSL-BOOTTEST verify rc=${PIPESTATUS[0]} verity=$(vs)";;
  bootok) psl-update boot-ok 2>&1 | sed -u 's/^/PSL-BOOTTEST bootok: /'; echo "PSL-BOOTTEST bootok rc=${PIPESTATUS[0]}";;
  activate-*) psl-update activate "${step#activate-}" 2>&1 | sed -u 's/^/PSL-BOOTTEST activate: /'; echo "PSL-BOOTTEST $step rc=${PIPESTATUS[0]}";;
  rollback) psl-update rollback 2>&1 | sed -u 's/^/PSL-BOOTTEST rollback: /'; echo "PSL-BOOTTEST rollback rc=${PIPESTATUS[0]}";;
  canary) echo "PSL-BOOTTEST canary: reading (verity=$(vs))"; sleep 1
    if s=$(sha256sum 2>/dev/null < $TD/canary); then rc=0; else rc=1; fi
    echo "PSL-BOOTTEST canary rc=$rc content=$([ "${s%% *}" = "$(cat $TD/canary.sha256)" ] && echo intact || echo differs) verity=$(vs)";;
  veritytool) $TD/verity-dev-tests.sh $TD/psl-tool $TD 2>&1 | sed -u 's/^/PSL-BOOTTEST vt: /';;
  esac
done
echo "PSL-BOOTTEST meta=$(tr '\n' ' ' < /run/psl/meta/bootstate 2>/dev/null) logs=$(ls /run/psl/meta/logs 2>/dev/null | tr '\n' ' ')"
echo "PSL-BOOTTEST gadget=$(systemctl is-active psl-usb-gadget.service 2>/dev/null) udc=$(cat /sys/kernel/config/usb_gadget/psl/UDC 2>/dev/null) usb0=$(ip -br link show usb0 2>/dev/null | cut -d' ' -f1) ttyGS0=$(systemctl is-active serial-getty@ttyGS0.service 2>/dev/null)"
sed 's/^/PSL-BOOTTEST state: /' /run/psl/state
echo "PSL-BOOTTEST log-lines=$(wc -l < /run/psl/initramfs.log)"
echo "PSL-BOOTTEST done"
# 上面的转写进程是异步的：先关掉管道、等它把剩下的行写完再关机。否则关机抢在前面，最后几行（包括 done）到不了串口
# （TCG 下慢，碰巧来得及；Mac 原生 QEMU 的 HVF 下 A/B 场景的最后一次启动经常丢掉这几行）
exec >/dev/null 2>&1
for i in $(seq 100); do kill -0 $LOGGER 2>/dev/null || break; sleep 0.1; done
systemctl poweroff
U
chmod 755 /mnt/r/usr/lib/psl/boottest
ln -sf /etc/systemd/system/psl-boottest.service /mnt/r/etc/systemd/system/multi-user.target.wants/psl-boottest.service
# 只有测试镜像里有的东西（/usr/lib/psl/test）：
#   canary        不可压缩的一行文本（base64 的随机数），启动过程中没人读它。dm-verity 场景改它中间的一个字节：
#                 坏块只在测试点名去读的时候才被发现（T24、T25）
#   psl-tool、verity-dev-tests.sh、v.erofs、v.env   veritymap 的设备级测试（T27；Docker 的内核没有 DM_VERITY，跑不了）
TD=/mnt/r/usr/lib/psl/test; mkdir -p $TD $T/vt/usr/lib
head -c 196608 /dev/urandom | base64 -w0 > $TD/canary; sha256sum < $TD/canary | cut -d' ' -f1 > $TD/canary.sha256
head -c 2000000 /dev/urandom > $T/vt/usr/lib/blob; echo hello-verity > $T/vt/hello
mkfs.erofs --quiet -T0 -U 5f3c0b6e-7a1d-4c2e-9b8a-0c51d0a7e3aa $TD/v.erofs $T/vt
VT_D=$(stat -c %s $TD/v.erofs); /usr/lib/psl/mkverity $TD/v.erofs --salt 00112233aabb > $T/vt.info
printf 'VROOT=%s\nD=%s\nHELLO=hello-verity\nBLOB_SHA=%s\n' "$(sed -n 's/^root_hash=//p' $T/vt.info)" "$VT_D" "$(sha256sum < $T/vt/usr/lib/blob | cut -d' ' -f1)" > $TD/v.env
install -m755 /initramfs/psl-tool $TD/psl-tool; install -m755 /src/in-container/verity-dev-tests.sh $TD/verity-dev-tests.sh
log "只读根（erofs，参照 SteamOS 的只读 rootfs；原厂 GKI 没有 btrfs，但有 EROFS）+ var/home 镜像"
mkfs.erofs --quiet -zlz4hc -T0 $O/rootfs-test.erofs /mnt/r
log "A/B：槽镜像 v1（上面的 erofs + dm-verity）和 v2（只改了 image-info 里的版本号和发布序号）"
cp --sparse=always $O/rootfs-test.erofs $O/ab-v1.img
/usr/lib/psl/mkverity $O/ab-v1.img --salt 5a5a01 > $O/ab-v1.info
V1SEQ=$(sed -n 's/^IMAGE_SEQ=//p' /mnt/r/usr/lib/psl/image-info)
# canary 中间的一段在 v1 镜像里的字节偏移：不可压缩的内容 erofs 原样存放，所以能直接搜到。它所在的整个 4K 块必须都是 canary
CANARY_OFF=$(grep -obUaF -- "$(cut -c131073-131136 $TD/canary)" $O/ab-v1.img | head -1 | cut -d: -f1)
[ -n "$CANARY_OFF" ] && [ "$(dd if=$O/ab-v1.img bs=4096 skip=$((CANARY_OFF / 4096)) count=1 status=none | tr -d 'A-Za-z0-9+/' | wc -c)" = 0 ] \
  && grep -qF -f <(dd if=$O/ab-v1.img bs=4096 skip=$((CANARY_OFF / 4096)) count=1 status=none) $TD/canary \
  || { log "在 v1 镜像里找不到 canary（或它所在的块不全是 canary）：dm-verity 场景没法做"; exit 1; }
V1VER=$(sed -n 's/^IMAGE_VERSION=//p' /mnt/r/usr/lib/psl/image-info); COMPAT=$(sed -n 's/^COMPAT=//p' /mnt/r/usr/lib/psl/image-info)
sed -i -e "s/^IMAGE_VERSION=.*/IMAGE_VERSION=$V1VER+v2/" -e "s/^IMAGE_SEQ=.*/IMAGE_SEQ=$((V1SEQ + 1))/" /mnt/r/usr/lib/psl/image-info
mkfs.erofs --quiet -zlz4hc -T0 $O/ab-v2.img /mnt/r
sed -i -e "s/^IMAGE_VERSION=.*/IMAGE_VERSION=$V1VER/" -e "s/^IMAGE_SEQ=.*/IMAGE_SEQ=$V1SEQ/" /mnt/r/usr/lib/psl/image-info      # ext4 测试镜像保持原来的版本号
/usr/lib/psl/mkverity $O/ab-v2.img --salt 5a5a02 > $O/ab-v2.info
umount /mnt/r
# 更新包：测试用的 Ed25519 密钥对当场生成，只存在于这次素材里（私钥用完就删，不入库）
openssl genpkey -algorithm ed25519 -out $T/update-key.pem 2>/dev/null; openssl pkey -in $T/update-key.pem -pubout -out $T/update-pub.pem
/usr/lib/psl/mkupdate $O/ab-v2.img $O/bundle-v2.tar --version "$V1VER+v2" --seq $((V1SEQ + 1)) --min-initramfs 1 --compat "$COMPAT" --key $T/update-key.pem > $O/bundle-v2.manifest
rm -f $T/update-key.pem
# 两个应该被拒绝的小包（rootfs.img 是 4 KiB 的零：校验在写之前就失败）：签名之后改过 manifest；没有签名
mkdir -p $T/bx; tar -C $T/bx -xf $O/bundle-v2.tar manifest manifest.sig; head -c 4096 /dev/zero > $T/bx/rootfs.img
sed -i 's/^VERSION=.*/VERSION=6.6.6-evil/' $T/bx/manifest
tar -C $T/bx -cf $O/bundle-tampered.tar manifest manifest.sig rootfs.img
tar -C $T/bx -xf $O/bundle-v2.tar manifest; tar -C $T/bx -cf $O/bundle-unsigned.tar manifest rootfs.img
mkdir -p $T/var0; echo "written before first boot" > $T/var0/old-marker
# PSL 自己的 ext4 一律 4K 块：小文件系统默认是 1K 块，而 1K 块的 ext4 在 4K 扇区的设备（高通 UFS 多半是）上挂不上
mkfs.ext4 -q -F -b 4096 -L pslvar -d $T/var0 $O/var.img 192M
mkfs.ext4 -q -F -b 4096 -L pslhome $O/home.img 32M
mkdir -p $T/meta0 $T/meta-next $T/meta-tries
echo "NEXT_BOOT=android" > $T/meta-next/bootstate
printf 'SLOT0_ATTEMPTS=3\nBOOT_COUNT=7\n' > $T/meta-tries/bootstate
for m in meta0 meta-next meta-tries; do mkfs.ext4 -q -F -b 4096 -L pslmeta -d $T/$m $O/$m.img 16M; done

# A/B 测试盘用的 var 和 psl_meta：
#   var-ab：槽 0 的 var，/etc 上层里预先放了更新公钥（装了公钥的设备只接受签名的更新包）
#   meta-new1：默认槽 1 是新装的（new），槽 0 是好的   meta-ab2：两个槽都是好的
#   meta-badhash：槽 0 记录的 root hash 是错的，槽 1 是 bad
#   meta-minseq：防降级的下限（MIN_SEQ）比手头所有的包都高（装过更新的版本、又回退到旧槽的设备）
mkdir -p $T/meta-minseq; printf 'ACTIVE=0\nSLOT0_STATE=good\nMIN_SEQ=99\n' > $T/meta-minseq/bootstate
mkdir -p $T/var-ab/lib/overlays/etc/upper/psl/update-keys $T/var-ab/lib/overlays/etc/work $T/meta-new1 $T/meta-ab2 $T/meta-badhash
cp $T/update-pub.pem $T/var-ab/lib/overlays/etc/upper/psl/update-keys/test.pem; echo "written before first boot" > $T/var-ab/old-marker
mkfs.ext4 -q -F -b 4096 -L pslvar0 -d $T/var-ab $O/var-ab.img 96M
mkfs.ext4 -q -F -b 4096 -L pslvar1 $O/var-ab1.img 96M
printf 'ACTIVE=1\nSLOT1_STATE=new\nSLOT0_STATE=good\n' > $T/meta-new1/bootstate
printf 'ACTIVE=0\nSLOT0_STATE=good\nSLOT1_STATE=good\n' > $T/meta-ab2/bootstate
printf 'ACTIVE=0\nSLOT0_STATE=good\nSLOT0_ROOTHASH=%064d\nSLOT1_STATE=bad\n' 0 > $T/meta-badhash/bootstate
for m in meta-new1 meta-ab2 meta-badhash meta-minseq; do mkfs.ext4 -q -F -b 4096 -L pslmeta -d $T/$m $O/$m.img 16M; done

log "super.img（AOSP lpmake，真实的 liblp 格式）"
# lpmake 把分区里的零也实打实写出来（几个 GiB）。写完马上把全零的块变回空洞（fallocate -d，内容不变），能 fstrim 的话
# 把空间还给下面的磁盘：Builder VM 里 /out 在缓存盘上，缓存盘是宿主上的稀疏文件，不还就一直占着宿主的空间。
# Docker 里 /out 是宿主目录，fstrim 不支持，忽略
holes() { fallocate -d "$@" 2>/dev/null || true; fstrim /out >/dev/null 2>&1 || true; }
A=1048576; al() { echo $(( ( $(stat -c %s $1) + A - 1 ) / A * A )); }
S_SYS=$(al $O/system.img); S_ODM=$(al $O/odm.img); S_SD=$(al $O/system_dlkm.img); S_VD=$(al $O/vendor_dlkm.img); S_V=$(al $O/vendor.img); S_L=$(al $O/rootfs-test.ext4)
S_RO=$(al $O/rootfs-test.erofs); S_VAR=$(al $O/var.img); S_H=$(al $O/home.img); S_M=$(al $O/meta0.img)
SUM=$((S_SYS+S_ODM+S_SD+S_VD+S_V+S_L+S_RO+S_VAR+S_H+3*S_M)); DEV=$((SUM + 16*A))
# --virtual-ab：和原厂一样是 Virtual A/B 设备的 v10.2 元数据（256 字节扩展头）。
# system_a-cow：上次 OTA（目标槽 _a）合并完成后 libsnapshot 留在 LP 元数据里的 COW 分区，不应挡住 Linux
lpmake --metadata-size 65536 --super-name super --metadata-slots 3 --device super:$DEV --virtual-ab \
  --group psl_dynamic_partitions_a:$SUM --group psl_dynamic_partitions_b:$SUM \
  --partition system_dlkm_a:readonly:$S_SD:psl_dynamic_partitions_a --image system_dlkm_a=$O/system_dlkm.img \
  --partition vendor_dlkm_a:readonly:$S_VD:psl_dynamic_partitions_a --image vendor_dlkm_a=$O/vendor_dlkm.img \
  --partition vendor_a:readonly:$S_V:psl_dynamic_partitions_a --image vendor_a=$O/vendor.img \
  --partition system_a:readonly:$S_SYS:psl_dynamic_partitions_a --image system_a=$O/system.img \
  --partition odm_a:none:$S_ODM:psl_dynamic_partitions_a --image odm_a=$O/odm.img \
  --partition psl_root0:none:$S_L --image psl_root0=$O/rootfs-test.ext4 \
  --partition psl_root1:readonly:$S_RO --image psl_root1=$O/rootfs-test.erofs \
  --partition psl_var1:none:$S_VAR --image psl_var1=$O/var.img \
  --partition psl_home:none:$S_H --image psl_home=$O/home.img \
  --partition psl_meta:none:$S_M --image psl_meta=$O/meta0.img \
  --partition psl_meta_next:none:$S_M --image psl_meta_next=$O/meta-next.img \
  --partition psl_meta_tries:none:$S_M --image psl_meta_tries=$O/meta-tries.img \
  --partition system_dlkm_b:readonly:0:psl_dynamic_partitions_b --partition vendor_dlkm_b:readonly:0:psl_dynamic_partitions_b \
  --partition system_a-cow:none:$A \
  --output $O/super.img >/dev/null
holes $O/super.img
lpdump $O/super.img > $O/super.lpdump.txt
# A/B 测试盘的 super：两个根槽（psl_root0 装 v1，psl_root1 空着、且故意标成 readonly——非活动槽由 initramfs 强制可写映射）、
# 两个 var、home、psl_meta（空的 bootstate）和四个预置状态的 psl_meta_*。根槽比镜像大 16 MiB
S_AB=$(( $(al $O/ab-v1.img) + 16*A )); S_VAB=$(al $O/var-ab.img)
lpmake --metadata-size 65536 --super-name super --metadata-slots 3 --device super:$((2*S_AB + 2*S_VAB + S_H + 5*S_M + 16*A)) --virtual-ab \
  --partition psl_root0:none:$S_AB --image psl_root0=$O/ab-v1.img \
  --partition psl_root1:readonly:$S_AB \
  --partition psl_var0:none:$S_VAB --image psl_var0=$O/var-ab.img \
  --partition psl_var1:none:$S_VAB --image psl_var1=$O/var-ab1.img \
  --partition psl_home:none:$S_H --image psl_home=$O/home.img \
  --partition psl_meta:none:$S_M --image psl_meta=$O/meta0.img \
  --partition psl_meta_new1:none:$S_M --image psl_meta_new1=$O/meta-new1.img \
  --partition psl_meta_ab2:none:$S_M --image psl_meta_ab2=$O/meta-ab2.img \
  --partition psl_meta_badhash:none:$S_M --image psl_meta_badhash=$O/meta-badhash.img \
  --partition psl_meta_minseq:none:$S_M --image psl_meta_minseq=$O/meta-minseq.img \
  --output $O/super-ab.img >/dev/null
holes $O/super-ab.img
lpdump $O/super-ab.img > $O/super-ab.lpdump.txt
lp_start() { awk -v n="Name: $1" '$0 ~ n"$" {f = 1} f && / linear / {print $NF; exit}' $O/super-ab.lpdump.txt; }
# 各分区在测试盘里的字节偏移（GPT 分区从 1 MiB 开始）：QEMU 测试在盘的副本上直接改字节、复制槽
{ echo "ROOT0_OFF=$(( A + $(lp_start psl_root0) * 512 ))"; echo "ROOT1_OFF=$(( A + $(lp_start psl_root1) * 512 ))"
  echo "V1_SIZE=$(stat -c %s $O/ab-v1.img)"; echo "V1_ROOT_HASH=$(sed -n 's/^root_hash=//p' $O/ab-v1.info)"
  echo "V2_ROOT_HASH=$(sed -n 's/^root_hash=//p' $O/ab-v2.info)"; echo "V1_VERSION=$V1VER"
  echo "V1_SEQ=$V1SEQ"; echo "V1_DATA_SIZE=$(( $(sed -n 's/^data_blocks=//p' $O/ab-v1.info) * 4096 ))"; echo "CANARY_OFF=$CANARY_OFF"; } > $O/ab.env
cat $O/ab.env >&2
# 另一个小 super：只有 *-cow 分区、没有 PSL 根分区：*-cow 只记日志，回 Android 的原因应是找不到根
lpmake --metadata-size 65536 --super-name super --metadata-slots 3 --device super:$((S_SD + S_SD + 8*A)) \
  --group psl_dynamic_partitions_a:$((2*S_SD)) \
  --partition system_dlkm_a:readonly:$S_SD:psl_dynamic_partitions_a --image system_dlkm_a=$O/system_dlkm.img \
  --partition system_a-cow:none:$S_SD --output $O/super-cow.img >/dev/null
holes $O/super-cow.img

# GPT 磁盘：$1=输出 $2=分区名 $3=分区内容镜像
gpt_disk() {
  sz=$(stat -c %s $3); secs=$(( (sz + 511) / 512 ))
  rm -f $1; truncate -s $(( sz + 4*A )) $1
  printf 'label: gpt\nstart=2048, size=%s, name=%s\n' $secs $2 | sfdisk -q $1
  dd if=$3 of=$1 bs=1M seek=1 conv=notrunc,sparse status=none
}
log "测试磁盘"
gpt_disk $O/disk-super.img super $O/super.img
gpt_disk $O/disk-super-cow.img super $O/super-cow.img
gpt_disk $O/disk-ab.img super $O/super-ab.img
mkdir -p $T/userdata/linux; cp --sparse=always $O/rootfs-test.ext4 $T/userdata/linux/rootfs.img
mkfs.ext4 -q -F -b 4096 -L userdata -d $T/userdata $O/userdata.fs $(( S_L/A + 128 ))M
gpt_disk $O/disk-userdata.img userdata $O/userdata.fs
cp --sparse=always $O/rootfs-test.ext4 $O/disk-usb.img            # 无分区表、卷标 pslroot，相当于 U 盘
# 模拟 Android/固件分区所在的盘：blockdev_ro 应把这些分区和整盘锁成只读
rm -f $O/disk-fw.img; truncate -s 40M $O/disk-fw.img
printf 'label: gpt\nsize=2048, name=abl_a\nsize=2048, name=boot_a\nsize=16384, name=persist\nsize=2048, name=misc\nsize=16384, name=modem_a\n' | sfdisk -q $O/disk-fw.img
part_start() { sfdisk -d ${3:+--sector-size $3} "$1" | awk -F'[=,]' -v n="name=\"$2\"" 'index($0,n){gsub(/ /,"",$2); print $2}'; }   # [$3=扇区大小]
mkdir -p $T/persist/test; printf 'Intf0MacAddress=00A0C6123456\n' > $T/persist/test/wlan_mac.bin
mkfs.ext4 -q -F -b 4096 -L persist -d $T/persist $O/persist.fs 8M
dd if=$O/persist.fs of=$O/disk-fw.img bs=512 seek=$(part_start $O/disk-fw.img persist) conv=notrunc status=none
truncate -s 8M $O/modem.fs; mkfs.vfat -n MODEM $O/modem.fs >/dev/null
mkdir -p /mnt/m; mount -o loop $O/modem.fs /mnt/m; mkdir -p /mnt/m/image; echo "psl modem image" > /mnt/m/image/psl-modem.mdt; umount /mnt/m
dd if=$O/modem.fs of=$O/disk-fw.img bs=512 seek=$(part_start $O/disk-fw.img modem_a) conv=notrunc status=none
# misc 里 AOSP 的 Virtual A/B 消息：偏移 32 KiB，version 2，magic 0x56740AB0，merge_status，source_slot。
# 进过 Android 的真机上 boot control HAL 都会初始化它：普通盘是 0（NONE），另一份是 3（MERGING）
MISC_START=$(part_start $O/disk-fw.img misc)
printf '\002\260\012\164\126\000\000' | dd of=$O/disk-fw.img bs=1 seek=$(( MISC_START*512 + 32768 )) conv=notrunc status=none
cp $O/disk-fw.img $O/disk-fw-vab.img
printf '\003' | dd of=$O/disk-fw-vab.img bs=1 seek=$(( MISC_START*512 + 32768 + 5 )) conv=notrunc status=none
mkdir -p $T/empty; mkfs.ext4 -q -F -b 4096 -L notroot -d $T/empty $O/notroot.fs 32M
gpt_disk $O/disk-norootfs.img linux $O/notroot.fs                  # 名为 linux 的分区，但上面没有 systemd

# 4096 字节逻辑扇区的盘（参照 Steam Frame 研究虚拟机按 4K 扇区挂载 UFS 镜像；高通 UFS 多为 4K 扇区）：GPT 用 4K 扇区，
# 里面有 misc（VAB 状态 NONE）、没有 systemd 的 linux、只含 psl_meta（4K 块 ext4）的 super。QEMU 以 logical_block_size=4096 挂载
log "4K 扇区盘"
mkdir -p $T/meta4k; mkfs.ext4 -q -F -b 4096 -L pslmeta -d $T/meta4k $O/meta4k.img 16M
lpmake --metadata-size 65536 --super-name super --metadata-slots 3 --device super:$((24 * A)) --virtual-ab \
  --partition psl_meta:none:$((16 * A)) --image psl_meta=$O/meta4k.img --output $O/super4k.img >/dev/null
rm -f $O/disk-4k.img; truncate -s 64M $O/disk-4k.img
printf 'label: gpt\nsize=256, name=misc\nsize=8192, name=linux\nsize=6144, name=super\n' | sfdisk -q --sector-size 4096 $O/disk-4k.img
dd if=$O/notroot.fs of=$O/disk-4k.img bs=4096 seek=$(part_start $O/disk-4k.img linux 4096) conv=notrunc status=none
dd if=$O/super4k.img of=$O/disk-4k.img bs=4096 seek=$(part_start $O/disk-4k.img super 4096) conv=notrunc status=none
printf '\002\260\012\164\126\000\000' | dd of=$O/disk-4k.img bs=1 seek=$(( $(part_start $O/disk-4k.img misc 4096) * 4096 + 32768 )) conv=notrunc status=none

log "回退测试用的伪 /init.android"
mkdir -p $T/fake-android
cat > $T/fake-android/init.android <<'U'
#!/bin/sh
# 伪 Android 第一阶段 init：报告接手时的状态然后关机
/bin/busybox mount -t proc proc /proc 2>/dev/null; /bin/busybox mount -t sysfs sysfs /sys 2>/dev/null
echo "FAKE-ANDROID-INIT pid=$$ self=$0 argv=[$*]"
echo "FAKE-ANDROID-INIT newroot_mounted=$(grep -c ' /new_root ' /proc/mounts) dm=$(ls /sys/block | grep -c '^dm-') loops_bound=$(cat /sys/block/loop*/loop/backing_file 2>/dev/null | wc -l) mounts=$(wc -l < /proc/mounts) ro=$(cat /sys/block/vd*/ro /sys/class/block/vd*[0-9]/ro 2>/dev/null | tr -d '\n')"
echo "FAKE-ANDROID-INIT modules=$(cut -d' ' -f1 /proc/modules | tr '\n' ' ')"
# 真正的原厂 init 的 SwitchRoot 会把 / 以外的所有挂载 MS_MOVE 进 /system，有一个移不动就 FATAL：
# 列出除了 rootfs（第一行）和自己刚挂的 proc、sysfs（最后两行）以外的挂载，必须为空
echo "FAKE-ANDROID-INIT leftover=[$(awk -v n=$(wc -l < /proc/mounts) 'NR > 1 && NR <= n - 2 {printf "%s ", $2}' /proc/mounts)]"
echo "FAKE-ANDROID-INIT vda_logical_block_size=$(cat /sys/block/vda/queue/logical_block_size 2>/dev/null)"
echo "FAKE-ANDROID-INIT init_is_android=$(grep -q FAKE-ANDROID /init && echo 1 || echo 0) init_android_left=$([ -e /init.android ] && echo yes || echo no) mdev_running=$(pidof mdev >/dev/null && echo yes || echo no)"
/bin/busybox poweroff -f
U
chmod 755 $T/fake-android/init.android
(cd $T/fake-android && echo init.android | bsdtar --format=newc --uid 0 --gid 0 -cf - -T -) | lz4 -l -9 -f -q - $O/fake-android.cpio.lz4
rm -f $O/ab-v1.img $O/ab-v2.img $O/var-ab.img $O/var-ab1.img $O/super-ab.img
rm -f $O/*.fs $O/modem.fs $O/system_dlkm.img $O/vendor_dlkm.img $O/vendor.img $O/system.img $O/odm.img $O/var.img $O/home.img $O/meta*.img $O/super-cow.img $O/super4k.img
ls -la $O
log "完成"
