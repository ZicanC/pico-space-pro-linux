#!/bin/bash
# 在 psl-alarm-host 容器（--privileged）里运行。由 build-rootfs.sh 调用，不要直接运行。
#   /src   : stageA/rootfs（只读）
#   /cache : 包缓存与锁定的同步数据库（读写）
#   /out   : 输出目录
#   /stock : （可选）原厂 fs 目录，仅 PSL_WITH_STOCK_MODULES=1 时挂载
set -euo pipefail
MODE=${1:?relock|relock-keep|build}
source /src/rootfs.conf
log() { printf '[mkrootfs %s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }

PKGS=$(sed -e 's/#.*//' /src/packages.txt | xargs)
LOCKDB=/cache/rootfs-lock-db
PKGCACHE=/cache/pkg
mkdir -p "$LOCKDB" "$PKGCACHE"

# 宿主（引导环境）的密钥环：来自已验签的 tarball 里的 archlinuxarm-keyring
log "初始化宿主 pacman 密钥环"
pacman-key --init >/dev/null 2>&1
pacman-key --populate archlinuxarm >/dev/null 2>&1

CONF=/tmp/pacman.conf
{
  echo "[options]"
  echo "Architecture = aarch64"
  echo "SigLevel = Required DatabaseOptional"
  echo "LocalFileSigLevel = Required"
  echo "ParallelDownloads = 4"
  echo "DisableDownloadTimeout"
  for r in $ALARM_REPOS; do echo "[$r]"; echo "Server = $ALARM_MIRROR"; done
} > $CONF

if [ "$MODE" = relock ] || [ "$MODE" = relock-keep ]; then
  rm -rf /tmp/rdb; mkdir -p /tmp/rdb/sync /tmp/emptyroot
  if [ "$MODE" = relock-keep ]; then
    # 加包：不刷新数据库，用已锁定的那一份解析，已有的包版本不变（镜像站上必须还有这些版本的文件）
    log "用已锁定的同步数据库重新解析（不刷新）"
    for r in $ALARM_REPOS; do [ -f $LOCKDB/$r.db ] || { log "没有锁定的数据库 $r.db：先 --relock"; exit 1; }; cp $LOCKDB/$r.db /tmp/rdb/sync/; done
  else
    log "刷新同步数据库（$ALARM_MIRROR）"
    pacman --config $CONF --dbpath /tmp/rdb --root /tmp/emptyroot -Sy >/dev/null
  fi
  log "解析依赖闭包"
  pacman --config $CONF --dbpath /tmp/rdb --root /tmp/emptyroot -Sp --noconfirm \
      --print-format '%r %n %v %f' $PKGS | sort -k2 > /tmp/resolved
  log "下载 $(wc -l < /tmp/resolved) 个包到缓存"
  pacman --config $CONF --dbpath /tmp/rdb --root /tmp/emptyroot --cachedir $PKGCACHE \
      -Sw --noconfirm $PKGS >/dev/null
  if [ "$MODE" = relock ]; then rm -f $LOCKDB/*.db; for r in $ALARM_REPOS; do cp /tmp/rdb/sync/$r.db $LOCKDB/; done; fi
  {
    echo "# 由 build-rootfs.sh --$MODE 于 $(date -u +%Y-%m-%dT%H:%M:%SZ) 生成。不要手改。"
    echo "# 镜像站: $ALARM_MIRROR"
    for r in $ALARM_REPOS; do echo "#db $r $(sha256sum $LOCKDB/$r.db | cut -d' ' -f1)"; done
    echo "# repo name version filename sha256"
    while read -r repo name ver file; do
      echo "$repo $name $ver $file $(sha256sum $PKGCACHE/$file | cut -d' ' -f1)"
    done < /tmp/resolved
  } > /out/packages.lock
  log "锁文件已写入（$(grep -vc '^#' /out/packages.lock) 个包）"
  exit 0
fi

# ---------------- build ----------------
LOCK=/src/packages.lock
[ -f $LOCK ] || { log "缺少 packages.lock，先运行 --relock"; exit 1; }
log "校验锁定的同步数据库"
for r in $ALARM_REPOS; do
  want=$(awk -v r=$r '$1=="#db" && $2==r {print $3}' $LOCK)
  got=$(sha256sum $LOCKDB/$r.db | cut -d' ' -f1)
  [ "$want" = "$got" ] || { log "数据库 $r.db 与锁文件不符"; exit 1; }
done
log "校验缓存中的包（缺失的按精确文件名从镜像站补下载）"
missing=0
while read -r repo name ver file sum; do
  case "$repo" in \#*) continue;; esac
  if [ ! -f $PKGCACHE/$file ]; then missing=1; continue; fi
  echo "$sum  $PKGCACHE/$file" | sha256sum -c --quiet - || { log "sha256 不符: $file"; exit 1; }
done < $LOCK

R=/build/root
# pacman 本地库放在 /usr 里（参照 SteamOS 的 /usr/lib/holo/pacmandb）：只读根 + 独立 /var 时既不会被盖住，
# 也不会和根文件系统的内容对不上
DBP=$R/usr/lib/psl/pacman
rm -rf /build; mkdir -p $DBP/sync $R/proc $R/sys $R/dev $R/run $R/tmp
for r in $ALARM_REPOS; do cp $LOCKDB/$r.db $DBP/sync/; done
mount -t proc proc $R/proc; mount -t sysfs sys $R/sys; mount --rbind /dev $R/dev; mount -t tmpfs tmp $R/run
cleanup() { umount -R $R/dev $R/proc $R/sys $R/run 2>/dev/null || true; }
trap cleanup EXIT

log "安装 $(grep -vc '^#' $LOCK) 个锁定的包到 $R"
pacman --config $CONF --root $R --dbpath $DBP --cachedir $PKGCACHE -S --noconfirm --needed $PKGS > /build/pacman-install.log 2>&1 \
  || { tail -50 /build/pacman-install.log; exit 1; }
[ $missing = 0 ] || log "（已从镜像站补齐缓存中缺失的包）"

# 默认用户要在装本地包之前建好：psl-compositor 的 sysusers.d 有一行 "m psl video"，用户不存在时 systemd-sysusers
# 会自己建一个系统用户 psl（UID 不是 1000）
chroot $R useradd -m -u $DEFAULT_USER_UID -G wheel -s /bin/bash $DEFAULT_USER
# 本地包（/src/local-packages.txt）：文件由 build-rootfs.sh 按路径取来放在 /cache/localpkg，这里再核对一遍 sha256。
# 它们没有签名（不是仓库里的包），完整性靠这份清单里的哈希
: > /build/local-locked; LP=()
while read -r name sum path; do
  case "$name" in ""|"#"*) continue;; esac
  f=/cache/localpkg/${path##*/}
  echo "$sum  $f" | sha256sum -c --quiet - || { log "本地包 $name 的 sha256 不符"; exit 1; }
  [ "$(pacman -Qp "$f" 2>/dev/null | cut -d' ' -f1)" = "$name" ] || { log "$f 不是包 $name"; exit 1; }
  pacman -Qp "$f" >> /build/local-locked; LP+=("$f")
done < /src/local-packages.txt
if [ ${#LP[@]} -gt 0 ]; then
  log "安装 ${#LP[@]} 个本地包（$(cut -d' ' -f1 /build/local-locked | xargs)）"
  sed 's/^LocalFileSigLevel = .*/LocalFileSigLevel = Optional/' $CONF > /tmp/pacman-local.conf
  pacman --config /tmp/pacman-local.conf --root $R --dbpath $DBP --cachedir $PKGCACHE -U --noconfirm "${LP[@]}" > /build/pacman-local.log 2>&1 \
    || { tail -50 /build/pacman-local.log; exit 1; }
fi

log "核对已安装集合与锁文件一致"
pacman --config $CONF --root $R --dbpath $DBP -Q | sort > /build/installed
{ awk '!/^#/ {print $2" "$3}' $LOCK; cat /build/local-locked; } | sort > /build/locked
diff -u /build/locked /build/installed || { log "已安装集合与锁文件不同"; exit 1; }

# 可复现的时间戳：锁定包里最新的构建时间
EPOCH=$(cat $DBP/local/*/desc | awk 'f{print;f=0} /^%BUILDDATE%/{f=1}' | sort -n | tail -1)
export SOURCE_DATE_EPOCH=$EPOCH
log "SOURCE_DATE_EPOCH=$EPOCH ($(date -u -d @$EPOCH +%F))"

log "应用 overlay 与系统配置"
# 只放文件，不改已有目录的权限/属主（--no-overwrite-dir），overlay 文件一律 root:root
tar -C /src/overlay --owner=0 --group=0 -cf - . | tar -C $R -xf - --no-overwrite-dir
if grep -q '^#DBPath' $R/etc/pacman.conf; then sed -i 's|^#DBPath.*|DBPath      = /usr/lib/psl/pacman/|' $R/etc/pacman.conf
else sed -i 's|^\[options\]|[options]\nDBPath      = /usr/lib/psl/pacman/|' $R/etc/pacman.conf; fi
grep -q '^DBPath *= */usr/lib/psl/pacman/' $R/etc/pacman.conf || { log "pacman.conf 里没能设置 DBPath"; exit 1; }
# 只保留锁定过的仓库（rootfs.conf 的 ALARM_REPOS）。ALARM 自带的 pacman.conf 还有 [aur]：它不在 packages.lock 里，
# 目标上按锁定快照装包时永远同步不上，pacman -Q 每次都为它报一条警告
awk -v keep=" $ALARM_REPOS " '/^\[/ { s = $0; gsub(/[][]/, "", s); drop = (s != "options" && index(keep, " " s " ") == 0) } !drop' \
  $R/etc/pacman.conf > $R/etc/pacman.conf.psl && cat $R/etc/pacman.conf.psl > $R/etc/pacman.conf && rm -f $R/etc/pacman.conf.psl
[ "$(sed -n 's/^\[\(.*\)\]$/\1/p' $R/etc/pacman.conf | grep -vx options | xargs)" = "$ALARM_REPOS" ] || { log "pacman.conf 的仓库列表与 ALARM_REPOS 不一致"; exit 1; }
# 镜像的身份（更新工具用它判断兼容性和版本；写在只读根里，随槽走）
IMAGE_VERSION="$ROOTFS_VERSION-$(date -u -d @$EPOCH +%Y%m%d)"
case "${ROOTFS_SEQ:-}" in ""|*[!0-9]*) log "rootfs.conf 的 ROOTFS_SEQ 必须是非负整数"; exit 1;; esac
printf 'IMAGE_VERSION=%s\nCOMPAT=%s\nSOURCE_DATE_EPOCH=%s\nIMAGE_SEQ=%s\nMIN_INITRAMFS_API=%s\n' "$IMAGE_VERSION" "$ROOTFS_COMPAT" "$EPOCH" "$ROOTFS_SEQ" "${ROOTFS_MIN_INITRAMFS_API:-0}" > $R/usr/lib/psl/image-info
chmod 0440 $R/etc/sudoers.d/10-wheel
ln -sf /usr/share/zoneinfo/UTC $R/etc/localtime
chroot $R locale-gen >/dev/null
chroot $R passwd -l root >/dev/null; chroot $R passwd -l $DEFAULT_USER >/dev/null
if [ -s /src/authorized_keys.local ]; then
  # 放在 /etc 而不是 ~/.ssh：换新的或重置过的 psl_home 之后照样能登录（sshd_config.d/10-psl.conf）
  install -D -m644 /src/authorized_keys.local $R/etc/ssh/authorized_keys.d/$DEFAULT_USER
fi
chroot $R systemctl preset-all >/dev/null 2>&1 || true
for u in $(awk '/^enable/{print $2}' /src/overlay/usr/lib/systemd/system-preset/10-psl.preset); do chroot $R systemctl enable $u >/dev/null 2>&1; done
# 有些单元会经别的单元的 Also= 又被启用（例如 systemd-homed），显式关掉
for u in $(awk '/^disable/{print $2}' /src/overlay/usr/lib/systemd/system-preset/10-psl.preset); do chroot $R systemctl disable $u >/dev/null 2>&1 || true; done
# preset-all 按 Arch 的 "disable *" 会删掉 overlay 里手工放的启用链接（例如 wlan0.device.wants），再放一次
tar -C /src/overlay --owner=0 --group=0 -cf - . | tar -C $R -xf - --no-overwrite-dir
# 原厂内核没有 devtmpfs：从软件包自带的单元生成去掉设备依赖的覆盖版本（以后升级时由 pacman hook 重新生成）
sh $R/usr/lib/psl/gen-unit-overrides $R || { log "gen-unit-overrides 失败"; exit 1; }
# 正式镜像去掉串口 root 自动登录——必须在第二次 overlay 之后，否则又被放回来
[ "${PSL_DEV_AUTOLOGIN:-1}" = 1 ] || rm -f $R/etc/systemd/system/serial-getty@.service.d/10-psl-autologin.conf
# 开发镜像：psl 用户口令锁定、只能用公钥登录，所以给 wheel 免密 sudo（参照 SteamOS 研究虚拟机的做法）；
# 正式镜像（PSL_DEV_AUTOLOGIN=0）保持要口令
[ "${PSL_DEV_AUTOLOGIN:-1}" = 1 ] && echo '%wheel ALL=(ALL:ALL) NOPASSWD: ALL' > $R/etc/sudoers.d/10-wheel
chmod 0440 $R/etc/sudoers.d/10-wheel          # git 只保存 644/755，sudo 要求 0440
ln -sf /run/systemd/resolve/stub-resolv.conf $R/etc/resolv.conf
mkdir -p $R/vendor $R/odm $R/vendor_dlkm $R/system_dlkm $R/android $R/mnt/vendor/persist $R/mnt/vendor/factory

if [ "${PSL_WITH_STOCK_MODULES:-0}" = 1 ]; then
  KVER=$(cat /src/.kver)
  log "复制原厂模块到 /usr/lib/modules/$KVER/android（镜像因此含专有文件，只能本地使用）"
  D=$R/usr/lib/modules/$KVER/android; mkdir -p $D
  cp -a /stock/vendor_dlkm/lib/modules $D/vendor_dlkm
  cp -a /stock/system_dlkm/lib/modules $D/system_dlkm
  touch $R/usr/lib/psl/CONTAINS-PROPRIETARY-MODULES
fi

cleanup; trap - EXIT
log "清理与规范化（为了可复现）"
rm -rf $DBP/sync/* $R/var/lib/pacman/sync $R/var/cache/pacman/pkg/* $R/var/log/pacman.log $R/etc/pacman.d/gnupg \
       $R/var/lib/systemd/random-seed $R/etc/ssh/ssh_host_* $R/var/log/journal/* $R/root/.bash_history \
       $R/etc/*- $R/etc/.pwd.lock $R/var/cache/ldconfig/aux-cache $R/etc/ca-certificates/extracted/java-cacerts.jks $R/var/lib/dbus/machine-id $R/tmp/* $R/run/*
# fontconfig 的缓存里有生成时刻的目录时间戳，每次构建都不一样；删掉，第一次用到字体时自己重建（在 /var 里）
rm -rf $R/var/cache/fontconfig/*
: > $R/etc/machine-id                              # 首次启动生成
for f in $DBP/local/*/desc; do awk -v e=$EPOCH 'p{print e;p=0;next} /^%INSTALLDATE%/{p=1} {print}' $f > $f.n && mv $f.n $f; done
DAYS=$((EPOCH/86400)); sed -i -E "s/^([^:]*:[^:]*:)[0-9]+:/\1$DAYS:/" $R/etc/shadow
find $R -xdev -print0 | xargs -0r touch -h -d "@$EPOCH"

log "生成清单"
# 产物先全部写到容器里的暂存目录 $S，最后用 publish 原子发布到 /out（见 publish.sh）：
# 内容没变的文件完全不动，变了的用 rename 换上去——绝不原地改写已经发布的文件
source /src/in-container/publish.sh
S=/build/stage; rm -rf $S; mkdir -p $S /out
rm -f /out/.*.new.*                                # 上次构建中途被打断留下的临时文件
(cd $R && find . -xdev -printf '%M %U %G %s %T@ %p -> %l\n' | LC_ALL=C sort -k6) > $S/tree.list
(cd $R && find . -xdev -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum) > $S/tree.sha256
{ echo "# name version (pacman -Q, root=$R)"; pacman --config $CONF --root $R --dbpath $DBP -Q; } > $S/packages.manifest
pacman --config $CONF --root $R --dbpath $DBP -Qqe | sort > $S/packages.explicit
du -sh --apparent-size $R | cut -f1 > $S/rootfs.du

log "mkfs.ext4 -d（固定 UUID / hash_seed / 时间）"
IMG=psl-rootfs-aarch64.ext4
truncate -s $ROOTFS_SIZE $S/$IMG
E2FSPROGS_FAKE_TIME=$EPOCH mkfs.ext4 -q -F -t ext4 -b 4096 -I 256 -L $ROOTFS_LABEL -U $ROOTFS_UUID \
  -E hash_seed=$ROOTFS_UUID,lazy_itable_init=0,lazy_journal_init=0,root_owner=0:0 -d $R $S/$IMG
E2FSPROGS_FAKE_TIME=$EPOCH e2fsck -fn $S/$IMG > $S/e2fsck.log 2>&1 || { cat $S/e2fsck.log; exit 1; }

log "mkfs.erofs + dm-verity 哈希树（只读根 / A/B 槽镜像；用新 rootfs 自己的 erofs-utils 和 veritysetup，在 chroot 里运行）"
EROFS=psl-rootfs-aarch64.erofs
VSALT=$(printf 'psl-verity:%s' "$ROOTFS_RO_UUID" | sha256sum | cut -d' ' -f1)   # 固定盐值：镜像可复现
mkdir -p $R/.psl-src $R/.psl-out
mount --bind $R $R/.psl-src; mount --bind $S $R/.psl-out; mount --rbind /dev $R/dev; mount -t proc proc $R/proc
chroot $R mkfs.erofs --quiet -zlz4hc -T$EPOCH -U $ROOTFS_RO_UUID -L $ROOTFS_RO_LABEL \
  --exclude-path=.psl-src --exclude-path=.psl-out /.psl-out/$EROFS /.psl-src
chroot $R fsck.erofs /.psl-out/$EROFS > $S/fsck-erofs.log 2>&1 || { cat $S/fsck-erofs.log; exit 1; }
EROFS_DATA=$(stat -c %s $S/$EROFS)
chroot $R /usr/lib/psl/mkverity /.psl-out/$EROFS --salt $VSALT --uuid $ROOTFS_RO_UUID > $S/verity.info
umount $R/.psl-src $R/.psl-out $R/proc; umount -R -l $R/dev; rmdir $R/.psl-src $R/.psl-out
VROOT=$(sed -n 's/^root_hash=//p' $S/verity.info)
[ ${#VROOT} = 64 ] || { log "mkverity 没有给出 root hash"; cat $S/verity.info; exit 1; }
(cd $S && sha256sum $IMG $EROFS packages.manifest > SHA256SUMS)
{
  echo "built_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "source_date_epoch=$EPOCH"
  echo "image_version=$IMAGE_VERSION compat=$ROOTFS_COMPAT"
  echo "image_seq=$ROOTFS_SEQ"
  echo "min_initramfs_api=${ROOTFS_MIN_INITRAMFS_API:-0}"
  echo "packages=$(pacman --config $CONF --root $R --dbpath $DBP -Q | wc -l)"
  echo "apparent_size=$(cat $S/rootfs.du)"
  echo "image_size=$ROOTFS_SIZE label=$ROOTFS_LABEL uuid=$ROOTFS_UUID"
  echo "erofs_size=$(stat -c %s $S/$EROFS) erofs_data_size=$EROFS_DATA label=$ROOTFS_RO_LABEL uuid=$ROOTFS_RO_UUID"
  echo "verity_root_hash=$VROOT"
  echo "stock_modules=${PSL_WITH_STOCK_MODULES:-0} dev_autologin=${PSL_DEV_AUTOLOGIN:-1}"
  echo "e2fsprogs=$(pacman --config $CONF -Q e2fsprogs | cut -d' ' -f2) (host)"
} > $S/build-info.txt

log "发布到 /out（原子替换；内容没变的文件不动）"
# 镜像只读（0444）：谁要改都得先复制一份。镜像先发布、SHA256SUMS 最后：中途读到的人会看到校验和对不上，而不是悄悄用了半套
publish $S/$IMG /out/$IMG 444
publish $S/$EROFS /out/$EROFS 444
for f in tree.list tree.sha256 packages.manifest packages.explicit rootfs.du e2fsck.log fsck-erofs.log verity.info build-info.txt SHA256SUMS; do
  publish $S/$f /out/$f 644
done
log "完成"
