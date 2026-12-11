#!/bin/bash
# 在 debian 容器里运行（由 build-initramfs.sh 调用）。
#   /src  : stageA/initramfs（只读）   /out : 输出   /tools : AOSP mkbootimg/avb（只读）
#   /stock: （可选）原厂 init_boot 解包目录，含 ramdisk（lz4 cpio）
set -euo pipefail
source /src/initramfs.conf
log() { printf '[initramfs %s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
export DEBIAN_FRONTEND=noninteractive
if [ -n "${DEBIAN_SNAPSHOT:-}" ]; then
  rm -f /etc/apt/sources.list.d/*
  echo "deb [check-valid-until=no] http://snapshot.debian.org/archive/debian/$DEBIAN_SNAPSHOT $DEBIAN_SUITE main" > /etc/apt/sources.list
fi
apt-get -o Acquire::Retries=5 update -qq >/dev/null
apt-get install -y -qq --no-install-recommends busybox-static e2fsck-static wireless-regdb gcc libc6-dev linux-libc-dev lz4 cpio python3 binutils file >/dev/null
dpkg-query -W -f '${Package} ${Version}\n' busybox-static e2fsck-static wireless-regdb gcc libc6-dev linux-libc-dev lz4 cpio > /out/build-deps.txt
log "构建依赖: $(tr '\n' ' ' < /out/build-deps.txt)"

export SOURCE_DATE_EPOCH=$PSL_INITRAMFS_EPOCH
W=/tmp/w; rm -rf $W; mkdir -p $W/rd
log "编译 psl-tool（静态）"
gcc -static -Os -Wall -Wextra -Werror -ffile-prefix-map=/src=. -o $W/psl-tool /src/src/psl-tool.c
strip --strip-all $W/psl-tool
$W/psl-tool selftest

BB=/bin/busybox
$BB --list > /tmp/applets
for a in sh mdev switch_root cttyhack setsid findfs losetup insmod mount umount telnetd ifconfig awk sed grep tr \
         mknod sleep cat cut ls mv cp find readlink blockdev killall date od zcat sort poweroff tac tail printf kill; do
  grep -qx $a /tmp/applets || { log "busybox 缺少 applet: $a"; exit 1; }
done
$BB sh -c 'x=a-b-c; [ "${x//-/_}" = a_b_c ]' || { log "busybox ash 不支持 \${var//}"; exit 1; }
$BB mdev --help 2>&1 | grep -q -- '-d' || { log "busybox mdev 不支持 -d（netlink 守护进程）"; exit 1; }
$BB umount --help 2>&1 | grep -q -- '-l' || { log "busybox umount 不支持 -l"; exit 1; }
log "busybox ash 单元测试（只用 busybox 的 applet）"
mkdir -p /tmp/bbin; for a in $($BB --list); do ln -sf $BB /tmp/bbin/$a; done
PATH=/tmp/bbin $BB sh /src/test/in-container/ash-unit.sh /src/src

log "组装 PSL ramdisk"
R=$W/rd
mkdir -p $R/{bin,sbin,etc,hooks,proc,sys,dev,run,tmp,new_root,usr/bin,usr/sbin,usr/share/psl}
install -m755 $BB $R/bin/busybox
for p in $($BB --list-full); do
  case "$p" in */init|linuxrc) continue;; esac
  [ -e "$R/$p" ] || ln -s /bin/busybox "$R/$p"
done
install -m755 $W/psl-tool $R/sbin/psl-tool
install -m755 /src/src/psl-telnet-login /src/src/psl-android $R/sbin/
# 静态 e2fsck（可写挂载 ext4 前检查）和无线监管数据库（cfg80211 在阶段 3 加载时就会请求 regulatory.db，
# 找不到会缓存失败结果；/lib 是 vendor ramdisk 里的真实目录，这些文件合并进去，内核默认路径能找到）
file -L /sbin/e2fsck.static | grep -q 'statically linked' || { log "e2fsck.static 不是静态链接"; exit 1; }
install -m755 /sbin/e2fsck.static $R/sbin/e2fsck
mkdir -p $R/lib/firmware
install -m644 /lib/firmware/regulatory.db /lib/firmware/regulatory.db.p7s $R/lib/firmware/
sed "s/@PSL_VERSION@/$PSL_VERSION/" /src/src/init > $R/init; chmod 755 $R/init
sed "s/@PSL_VERSION@/$PSL_VERSION/" /src/src/init_functions > $R/init_functions; chmod 644 $R/init_functions
install -m644 /src/src/psl-init.conf $R/etc/psl-init.conf
: > $R/etc/mdev.conf
echo "$PSL_VERSION" > $R/usr/share/psl/VERSION
mknod -m 600 $R/dev/console c 5 1; mknod -m 666 $R/dev/null c 1 3; mknod -m 644 $R/dev/kmsg c 1 11
# 钩子与 /config（和 mkinitcpio 一样：构建时就确定每个阶段有哪些钩子）
EH=; HK=; LH=; CH=
for h in $PSL_HOOKS; do
  [ -f /src/src/hooks/$h ] || { log "缺少钩子 $h"; exit 1; }
  install -m644 /src/src/hooks/$h $R/hooks/$h
  $BB sh -n $R/hooks/$h || { log "钩子 $h 语法错误"; exit 1; }
  grep -q '^run_earlyhook()' $R/hooks/$h && EH="$EH $h"
  grep -q '^run_hook()' $R/hooks/$h && HK="$HK $h"
  grep -q '^run_latehook()' $R/hooks/$h && LH="$LH $h"
  grep -q '^run_cleanuphook()' $R/hooks/$h && CH="$CH $h"
done
{ echo "# 由 build-initramfs.sh 生成"; echo "PSL_HOOKS=\"$PSL_HOOKS\""
  echo "EARLYHOOKS=\"${EH# }\""; echo "HOOKS=\"${HK# }\""; echo "LATEHOOKS=\"${LH# }\""; echo "CLEANUPHOOKS=\"${CH# }\""; } > $R/config
cat $R/config >&2
for f in init init_functions config; do $BB sh -n $R/$f || { log "$f 语法错误"; exit 1; }; done
# 守卫：ramdisk 里所有 ELF 都必须是静态的（vendor ramdisk 的 /lib 里没有 ld.so），顶层不能有 lib/bin/sbin 软链接
for f in $(find $R -type f); do
  if head -c 4 "$f" | grep -q 'ELF'; then file -L "$f" | grep -q 'statically linked' || { log "不是静态链接：${f#$R}"; exit 1; }; fi
done
for d in lib lib64 bin sbin usr/lib; do [ -L "$R/$d" ] && { log "顶层 /$d 是软链接，会和 vendor ramdisk 冲突"; exit 1; }; done

mkcpio() {  # $1=目录 $2=输出 .cpio.lz4
  find "$1" -exec touch -h -d "@$SOURCE_DATE_EPOCH" {} +
  (cd "$1" && find . -mindepth 1 -printf '%P\0' | LC_ALL=C sort -z | cpio --null -o -H newc -R 0:0 --reproducible --quiet) > "${2%.lz4}"
  lz4 -l -9 -f -q "${2%.lz4}" "$2"        # legacy 格式，和原厂 init_boot/vendor_boot ramdisk 一样
}
mkdir -p /out/initramfs
mkcpio $R /out/initramfs/psl-initramfs.cpio.lz4
cp $W/psl-tool /out/initramfs/psl-tool
log "PSL ramdisk: $(stat -c %s /out/initramfs/psl-initramfs.cpio.lz4) 字节"

if [ -f /stock/ramdisk ]; then
  log "合并原厂 init_boot ramdisk（原 /init → /init.android）——产物仅限本地"
  M=$W/merged; mkdir -p $M
  lz4 -dc /stock/ramdisk | (cd $M && cpio -idm --quiet --no-absolute-filenames)
  [ -f $M/init ] && [ ! -L $M/init ] || { log "原厂 ramdisk 里没有 /init"; exit 1; }
  mv $M/init $M/init.android
  for d in bin sbin etc usr hooks new_root run tmp lib; do [ -e $M/$d ] && [ ! -d $M/$d ] && { log "冲突: 原厂 ramdisk 里 /$d 不是目录"; exit 1; }; done
  # 显式检查冲突，而不是悄悄跳过（原厂 ramdisk 里已有的同名文件）
  # （同一个设备号的设备节点，例如 /dev/console、/dev/null，不算冲突，保留原厂的）
  conflicts=$(cd $R && find . ! -type d | while read -r f; do
    if [ -e "$M/$f" ] || [ -L "$M/$f" ]; then
      if [ -c "$f" ] && [ -c "$M/$f" ] && [ "$(stat -c %t:%T "$f")" = "$(stat -c %t:%T "$M/$f")" ]; then continue; fi
      echo "$f"
    fi
  done)
  [ -z "$conflicts" ] || { log "与原厂 init_boot ramdisk 冲突：$conflicts"; exit 1; }
  (cd $R && tar cf - --exclude=./dev .) | (cd $M && tar xf -)
  for n in console null kmsg; do [ -e $M/dev/$n ] || cp -a $R/dev/$n $M/dev/$n; done
  mkdir -p /out/local-only
  mkcpio $M /out/local-only/init_boot-ramdisk.psl+stock.cpio.lz4
  python3 /tools/mkbootimg/mkbootimg.py --header_version 4 --os_version $INIT_BOOT_OS_VERSION \
     --os_patch_level $INIT_BOOT_OS_PATCH_LEVEL --ramdisk /out/local-only/init_boot-ramdisk.psl+stock.cpio.lz4 \
     --output /out/local-only/init_boot.psl.img
  python3 /tools/avb/avbtool.py add_hash_footer --image /out/local-only/init_boot.psl.img \
     --partition_size $INIT_BOOT_PARTITION_SIZE --partition_name init_boot --algorithm NONE \
     --salt 7073 --prop com.android.build.init_boot.os_version:16
  # 容量：分区 - 4 KiB 头 - 64 KiB AVB footer 余量 - 合并后的 ramdisk，至少留 512 KiB
  RD=$(stat -c %s /out/local-only/init_boot-ramdisk.psl+stock.cpio.lz4); HEAD=$(( INIT_BOOT_PARTITION_SIZE - 4096 - 65536 - RD ))
  log "init_boot 余量：$HEAD 字节（合并后 ramdisk $RD 字节）"
  [ $HEAD -ge 524288 ] || { log "init_boot 余量不足"; exit 1; }
  rm -f /out/local-only/*.cpio
  (cd /out/local-only && sha256sum init_boot.psl.img init_boot-ramdisk.psl+stock.cpio.lz4 > SHA256SUMS)
  cat > /out/local-only/README.txt <<'T'
本目录的文件含原厂 init（来自原厂 init_boot ramdisk），只能留在本地：不入库、不上传、不刷写。
init_boot.psl.img 只是为了验证打包流程；它没有经过真机测试，AVB/解锁的影响见 work/stageA/README.md。
T
fi
rm -f /out/initramfs/*.cpio
(cd /out/initramfs && sha256sum psl-initramfs.cpio.lz4 psl-tool > SHA256SUMS)
{ echo "version=$PSL_VERSION"; echo "source_date_epoch=$SOURCE_DATE_EPOCH"; echo "debian_snapshot=${DEBIAN_SNAPSHOT:-none}";
  echo "busybox=$($BB | head -1)"; } > /out/initramfs/build-info.txt
log "完成"
