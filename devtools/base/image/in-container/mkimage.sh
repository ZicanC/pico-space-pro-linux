#!/bin/bash
# 在 psl-alarm-host 容器（--privileged，没有网络）里运行。由 base/image/build-image.sh 调用，不要直接运行。
# 从 [psl]（out/repo/psl）+ 锁定的 ALARM 快照把系统装进空根，做完系统配置，生成 erofs(+verity) 槽镜像（可选 ext4）。
# 系统配置的步骤与 stageA 的 rootfs/in-container/mkrootfs.sh 相同（照它的做法写的，不调用它）；差别只有
# “overlay 由包提供”，以及 base/DESIGN.md §3.1 写明归镜像步骤的那几件事。
# 用法：mkimage.sh <要装的 [psl] 包…>
# 挂载：
#   /src      stageA/rootfs（只读）：rootfs.conf、packages.lock、（可选）authorized_keys.local
#   /lockdb   stageA/cache/rootfs-lock-db（只读）：锁定的 core.db extra.db alarm.db
#   /cache-a  stageA/cache/pkg（只读）   /cache-b  devtools/cache/pkg（只读；XR 的依赖在这里）
#   /repo     out/repo/<仓库名>（只读）
#   /pub      （可选，只读）pubkey.asc + fingerprint：有的话 [psl] 按 SigLevel = Required 验签
#   /out      输出目录（除了镜像和清单，还有 etc-pacman.conf、packages.desc-alt：给 compare-tree.py 核对差别的内容）
# 环境：PSL_REPO_NAME（默认 psl）、PSL_IMAGE_EXT4=1（另外生成 ext4）、PSL_DEV_AUTOLOGIN（默认 1；0 = 正式镜像）、
#       PSL_IMAGE_META_ORDER=1（只把 [psl] 的包交给 pacman，不先列 packages.txt；见下面“安装顺序”）
set -euo pipefail
[ $# -ge 1 ] || { echo "用法：mkimage.sh <要装的 [psl] 包…>" >&2; exit 2; }
REPO_TARGETS=("$@")
NAME=${PSL_REPO_NAME:-psl}
WITH_EXT4=${PSL_IMAGE_EXT4:-0}
DEV=${PSL_DEV_AUTOLOGIN:-1}
# shellcheck disable=SC1091
source /src/rootfs.conf
log() { printf '[mkimage %s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
die() { log "错误：$*"; exit 1; }
trap 'log "错误：第 $LINENO 行的命令失败（${BASH_COMMAND}）"' ERR
export LC_ALL=C TZ=UTC
umask 022

B=/build
R=$B/root
# pacman 本地库放在 /usr 里（与 stageA 的镜像相同）
DBP=$R/usr/lib/psl/pacman
LOCK=/src/packages.lock
[ -f $LOCK ] || die "缺少 stageA/rootfs/packages.lock"
[ -f "/repo/$NAME.db" ] || die "仓库里没有 $NAME.db：先 psl repo build"

SIGNED=0
if [ -f /pub/pubkey.asc ] && [ -f /pub/fingerprint ]; then SIGNED=1; fi

log "初始化宿主 pacman 密钥环"
pacman-key --init >/dev/null 2>&1
pacman-key --populate archlinuxarm >/dev/null 2>&1
if [ $SIGNED = 1 ]; then
  FPR=$(tr -d ' \n' < /pub/fingerprint)
  pacman-key --add /pub/pubkey.asc >/dev/null 2>&1 || die "导入 [$NAME] 的公钥失败"
  pacman-key --lsign-key "$FPR" >/dev/null 2>&1 || die "本地信任 [$NAME] 的公钥失败"
  [ -f "/repo/$NAME.db.sig" ] || die "有公钥但仓库没有 $NAME.db.sig：先 psl repo sign"
fi

rm -rf $B
mkdir -p $B/pkgcache
CONF=$B/pacman.conf
{
  echo "[options]"
  echo "Architecture = aarch64"
  echo "SigLevel = Required DatabaseOptional"
  echo "LocalFileSigLevel = Required"
  echo "CacheDir = $B/pkgcache/"
  echo "CacheDir = /cache-a/"
  echo "CacheDir = /cache-b/"
  echo "[$NAME]"
  if [ $SIGNED = 1 ]; then echo "SigLevel = Required"; else echo "SigLevel = Never"; fi
  echo "Server = file:///repo"
  # 锁定的快照：数据库直接放进 sync 目录，包都在缓存里；服务器地址是假的（没有网络，也不该用到）
  for r in $ALARM_REPOS; do echo "[$r]"; echo "Server = file:///nonexistent/\$repo"; done
} > $CONF

log "校验锁定的同步数据库"
for r in $ALARM_REPOS; do
  want=$(awk -v r="$r" '$1=="#db" && $2==r {print $3}' $LOCK)
  got=$(sha256sum "/lockdb/$r.db" | cut -d' ' -f1)
  [ "$want" = "$got" ] || die "数据库 $r.db 与 packages.lock 不符"
done
log "校验缓存中锁定的包"
while read -r repo _name _ver file sum; do
  case "$repo" in \#*) continue;; esac
  [ -f "/cache-a/$file" ] || die "缓存里没有 ${file}（没有网络，不能补下载）：先运行 stageA 的 rootfs 构建"
  echo "$sum  /cache-a/$file" | sha256sum -c --quiet - || die "sha256 不符: $file"
done < $LOCK

mkdir -p $DBP/sync $R/proc $R/sys $R/dev $R/run $R/tmp
for r in $ALARM_REPOS; do cp "/lockdb/$r.db" $DBP/sync/; done
cp "/repo/$NAME.db" $DBP/sync/
[ $SIGNED = 0 ] || cp "/repo/$NAME.db.sig" $DBP/sync/
mount -t proc proc $R/proc; mount -t sysfs sys $R/sys; mount --rbind /dev $R/dev; mount -t tmpfs tmp $R/run
cleanup() { umount -R $R/dev $R/proc $R/sys $R/run 2>/dev/null || true; }
trap cleanup EXIT
PM=(pacman --config "$CONF" --root "$R" --dbpath "$DBP")

# 安装顺序：psl-base 依赖 packages.txt 的全部包，只写 `pacman -S psl-base` 装出来的包集合完全相同（install-check.sh
# 核对过），但事务里包的先后不同——动态分配的系统用户（tss、uuidd、alpm、pcscd）的 UID/GID 取决于谁先创建，
# 会与 stageA 的镜像不一样（/etc/passwd、/var 下属于它们的目录）。在这些用户有固定的 UID 之前，默认把
# packages.txt 的包按 stageA 的顺序列在前面（它们因此也是“显式安装”，与 stageA 相同），[psl] 的包跟在后面。
if [ "${PSL_IMAGE_META_ORDER:-0}" = 1 ]; then
  TARGETS=("${REPO_TARGETS[@]}")
  ORDER=meta
else
  # shellcheck disable=SC2207
  TARGETS=($(sed -e 's/#.*//' /src/packages.txt | xargs) "${REPO_TARGETS[@]}")
  ORDER=packages.txt
fi
log "安装 ${REPO_TARGETS[*]}（[$NAME] $([ $SIGNED = 1 ] && echo 验签 || echo 未签名)；事务顺序：${ORDER}）到 $R"
"${PM[@]}" -S --noconfirm --needed "${TARGETS[@]}" > $B/pacman-install.log 2>&1 \
  || { tail -50 $B/pacman-install.log; exit 1; }
# /run、/tmp 是上面为挂载先建的目录（权限与 filesystem 包里的不同，pacman 只警告；与 stageA 的构建相同），不算
if grep -E 'conflicting files|exists in filesystem|directory permissions differ|command failed to execute correctly' $B/pacman-install.log \
   | grep -vE "^warning: directory permissions differ on $R/(run|tmp)/\$" >&2; then
  die "安装日志里有文件冲突、目录权限不一致或失败的安装脚本"
fi

log "核对已安装集合：锁里的每个包都在、版本相同；锁以外的只能来自 [$NAME] 或它带进来的依赖"
"${PM[@]}" -Q | sort > $B/installed
awk '!/^#/ {print $2" "$3}' $LOCK | sort > $B/locked
comm -23 $B/locked $B/installed > $B/lock-missing
[ ! -s $B/lock-missing ] || { cat $B/lock-missing >&2; die "这些锁定的包没有装上或版本不同"; }
comm -13 $B/locked $B/installed > $B/extra
"${PM[@]}" -Sl "$NAME" | awk '{print $2" "$3}' | sort > $B/repo-pkgs
comm -12 $B/extra $B/repo-pkgs > $B/extra-repo
comm -23 $B/extra $B/repo-pkgs > $B/extra-alarm
log "锁以外：[$NAME] 的 $(wc -l < $B/extra-repo) 个包，ALARM 的 $(wc -l < $B/extra-alarm) 个依赖（$(cut -d' ' -f1 $B/extra-alarm | xargs)）"

# 可复现的时间戳：已装的包里最新的构建时间（与 stageA 相同的算法）
EPOCH=$(cat $DBP/local/*/desc | awk 'f{print;f=0} /^%BUILDDATE%/{f=1}' | sort -n | tail -1)
export SOURCE_DATE_EPOCH=$EPOCH
log "SOURCE_DATE_EPOCH=$EPOCH ($(date -u -d "@$EPOCH" +%F))"

log "系统配置"
PC=$R/etc/pacman.conf
if grep -q '^#DBPath' $PC; then sed -i 's|^#DBPath.*|DBPath      = /usr/lib/psl/pacman/|' $PC
else sed -i 's|^\[options\]|[options]\nDBPath      = /usr/lib/psl/pacman/|' $PC; fi
grep -q '^DBPath *= */usr/lib/psl/pacman/' $PC || die "pacman.conf 里没能设置 DBPath"
# 只保留锁定过的仓库（与 stageA 相同的改法），前面加一段注释掉的 [psl]。
# [psl] 还没有发布的位置，所以不能是生效的一节：pacman 同步时只要有一个仓库取不到数据库，整个 -Sy / -Syu 就失败，
# 连 core / extra / alarm 也不刷新（实测）。有了地址之后在设备上去掉注释、填上 Server。
# 这一段从 "# >>> psl" 到 "# <<< psl" 加后面一个空行，是这个文件与 stageA 的镜像唯一的差别（compare-tree.py 按这个核对），
# 也是镜像里“构建时仓库签没签名”的记录。
if [ $SIGNED = 1 ]; then
  PSL_SIGLEVEL="Required DatabaseOptional"; PSL_SIGNOTE="构建这个镜像时 [$NAME] 已签名，包按 SigLevel = Required 验过签（密钥指纹 ${FPR}）"
else
  PSL_SIGLEVEL="Never"; PSL_SIGNOTE="构建这个镜像时 [$NAME] 没有签名：它的包没有验签（repo_signed=0）"
fi
awk -v keep=" $ALARM_REPOS " -v name="$NAME" -v sig="$PSL_SIGLEVEL" -v note="$PSL_SIGNOTE" '
  /^\[/ { s = $0; gsub(/[][]/, "", s); drop = (s != "options" && index(keep, " " s " ") == 0)
          if (!drop && s != "options" && !done) {
            printf "# >>> psl\n# 这个镜像的 psl-* 等包来自仓库 [%s]（base/DESIGN.md §6）。%s。\n", name, note
            printf "# 仓库还没有发布的位置，所以这一节是注释掉的；有了地址之后去掉下面三行的注释并填上 Server。\n"
            printf "#[%s]\n#SigLevel = %s\n#Server = <仓库地址>\n# <<< psl\n\n", name, sig
            done = 1 } }
  !drop' $PC > $PC.psl && cat $PC.psl > $PC && rm -f $PC.psl
[ "$(sed -n 's/^\[\(.*\)\]$/\1/p' $PC | grep -vx options | xargs)" = "$ALARM_REPOS" ] || die "pacman.conf 里生效的仓库不是 ALARM_REPOS"
grep -q '^# >>> psl$' $PC && grep -q "^#\[$NAME\]\$" $PC || die "pacman.conf 里没能写入注释掉的 [$NAME]"
# 镜像的身份（更新工具用它判断兼容性和版本）
IMAGE_VERSION="$ROOTFS_VERSION-$(date -u -d "@$EPOCH" +%Y%m%d)"
case "${ROOTFS_SEQ:-}" in ""|*[!0-9]*) die "rootfs.conf 的 ROOTFS_SEQ 必须是非负整数";; esac
printf 'IMAGE_VERSION=%s\nCOMPAT=%s\nSOURCE_DATE_EPOCH=%s\nIMAGE_SEQ=%s\nMIN_INITRAMFS_API=%s\n' "$IMAGE_VERSION" "$ROOTFS_COMPAT" "$EPOCH" "$ROOTFS_SEQ" "${ROOTFS_MIN_INITRAMFS_API:-0}" > $R/usr/lib/psl/image-info
ln -sf /usr/share/zoneinfo/UTC $R/etc/localtime
chroot $R locale-gen >/dev/null
chroot $R useradd -m -u "$DEFAULT_USER_UID" -G wheel -s /bin/bash "$DEFAULT_USER"
chroot $R passwd -l root >/dev/null; chroot $R passwd -l "$DEFAULT_USER" >/dev/null
if [ -s /src/authorized_keys.local ]; then
  install -D -m644 /src/authorized_keys.local "$R/etc/ssh/authorized_keys.d/$DEFAULT_USER"
fi
PRESET=$R/usr/lib/systemd/system-preset/10-psl.preset
[ -f $PRESET ] || die "根里没有 10-psl.preset（psl-filesystem 没装上？）"
chroot $R systemctl preset-all >/dev/null 2>&1 || true
for u in $(awk '/^enable/{print $2}' $PRESET); do chroot $R systemctl enable "$u" >/dev/null 2>&1 || die "systemctl enable $u 失败"; done
for u in $(awk '/^disable/{print $2}' $PRESET); do chroot $R systemctl disable "$u" >/dev/null 2>&1 || true; done
# preset-all 和上面的 enable / disable 会删掉、也可能改写包里手工放的链接（默认 target、屏蔽单元、*.wants）。
# stageA 是把 overlay 再解一次（缺的补上、被改的也恢复）；这里对 [psl] 的每个包做同样的事：
#   1. 缺的文件（pacman -Qk）从包文件里取回；
#   2. 包里 etc/systemd/system 下的每个软链接：目标与包里的不同就取回（-Qk 只看在不在，看不出目标被改）；
#   3. 最后逐个核对目标，再 -Qk 一遍。
restored=0
: > $B/psl-links
while read -r pkg ver; do
  f=$(ls /repo/"$pkg-$ver"-*.pkg.tar.zst)
  miss=$({ "${PM[@]}" -Qk "$pkg" 2>&1 || true; } | sed -n "s|^warning: $pkg: $R/\(.*\) (No such file or directory)\$|\1|p")
  # 包里的软链接：“路径<TAB>目标”（单元名里没有空格和制表符）
  bsdtar -tvf "$f" 2>/dev/null | awk '$1 ~ /^l/ { n = 0; for (i = 1; i <= NF; i++) if ($i == "->") n = i
       if (n > 1 && $(n-1) ~ /^etc\/systemd\/system\//) printf "%s\t%s\n", $(n-1), $(n+1) }' > $B/links.$pkg
  changed=
  while IFS=$'\t' read -r path target; do
    printf '%s\t%s\t%s\n' "$pkg" "$path" "$target" >> $B/psl-links
    if [ -L "$R/$path" ] && [ "$(readlink "$R/$path")" != "$target" ]; then changed="$changed $path"; fi
  done < $B/links.$pkg
  [ -n "$miss$changed" ] || continue
  # shellcheck disable=SC2086
  bsdtar -xpf "$f" -C $R $miss $changed
  restored=$((restored + $(echo $miss $changed | wc -w)))
  [ -z "$miss" ] || log "preset 之后从 ${f##*/} 取回被删掉的：$(echo $miss)"
  [ -z "$changed" ] || log "preset 之后从 ${f##*/} 恢复目标被改掉的链接：$(echo $changed)"
done < $B/extra-repo
while IFS=$'\t' read -r pkg path target; do
  [ -L "$R/$path" ] && [ "$(readlink "$R/$path")" = "$target" ] \
    || die "$pkg 的链接 /$path 应指向 ${target}，现在是 $(readlink "$R/$path" 2>&1)"
done < $B/psl-links
while read -r pkg _ver; do
  "${PM[@]}" -Qk "$pkg" > $B/qk.log 2>&1 || { cat $B/qk.log >&2; die "$pkg 的文件不全"; }
done < $B/extra-repo
log "preset 之后：[$NAME] 的包在 etc/systemd/system 下的 $(wc -l < $B/psl-links) 个链接目标都与包里的相同（取回 $restored 个）"
# 从软件包自带的单元生成去掉设备依赖的覆盖版本（psl-system 的安装脚本已经做过；再做一次无害，与 stageA 的顺序相同）
sh $R/usr/lib/psl/gen-unit-overrides $R || die "gen-unit-overrides 失败"
if [ "$DEV" = 1 ]; then
  # 开发镜像：wheel 免密 sudo（文件在 psl-filesystem 的 backup=() 里，升级时不会被覆盖）
  echo '%wheel ALL=(ALL:ALL) NOPASSWD: ALL' > $R/etc/sudoers.d/10-wheel
else
  # 正式镜像去掉串口 root 自动登录：它是包里的文件，只删的话包升级时会回来，所以同时写 NoExtract
  AL=etc/systemd/system/serial-getty@.service.d/10-psl-autologin.conf
  sed -i "s|^\[options\]|[options]\nNoExtract   = $AL|" $PC
  grep -q "^NoExtract *= *$AL" $PC || die "pacman.conf 里没能写入 NoExtract"
  rm -f "$R/$AL"
fi
chmod 0440 $R/etc/sudoers.d/10-wheel
ln -sf /run/systemd/resolve/stub-resolv.conf $R/etc/resolv.conf
mkdir -p $R/vendor $R/odm $R/vendor_dlkm $R/system_dlkm $R/android $R/mnt/vendor/persist $R/mnt/vendor/factory

# pacman -Sy 的预演：镜像最终的 pacman.conf 原样拿来，只把每个仓库的 Server / Include 换成本地放着锁定数据库的目录，
# 用镜像自己的 pacman 同步——每个生效的仓库都必须同步成功（设备上第一次 pacman -Sy 不能因为配置而失败）
SC=$B/sync-check; mkdir -p $R/.psl-sync/mirror $R/.psl-sync/db $SC
for r in $ALARM_REPOS; do cp "/lockdb/$r.db" $R/.psl-sync/mirror/; done
sed -e '/^[[:space:]]*Include[[:space:]]*=/d' -e '/^[[:space:]]*Server[[:space:]]*=/d' $PC \
  | awk '{ print } /^\[/ && $0 != "[options]" { print "Server = file:///.psl-sync/mirror" }' > $R/.psl-sync/pacman.conf
if ! chroot $R pacman --config /.psl-sync/pacman.conf --dbpath /.psl-sync/db --noprogressbar -Sy > $SC/sync.log 2>&1; then
  cat $SC/sync.log >&2; rm -rf $R/.psl-sync; die "用镜像的 pacman.conf 做 pacman -Sy 失败"
fi
for r in $ALARM_REPOS; do [ -f "$R/.psl-sync/db/sync/$r.db" ] || { rm -rf $R/.psl-sync; die "pacman -Sy 没有同步 [$r]"; }; done
SYNCED=$(cd $R/.psl-sync/db/sync && ls ./*.db | sed 's|^\./||; s|\.db$||' | xargs)
rm -rf $R/.psl-sync
log "pacman -Sy 的预演：用镜像的 pacman.conf 同步了 ${SYNCED}"
cp $PC $B/etc-pacman.conf

cleanup; trap - EXIT
log "清理与规范化（为了可复现）"
rm -rf $DBP/sync/* $R/var/lib/pacman/sync $R/var/cache/pacman/pkg/* $R/var/log/pacman.log $R/etc/pacman.d/gnupg \
       $R/var/lib/systemd/random-seed $R/etc/ssh/ssh_host_* $R/var/log/journal/* $R/root/.bash_history \
       $R/etc/*- $R/etc/.pwd.lock $R/var/cache/ldconfig/aux-cache $R/etc/ca-certificates/extracted/java-cacerts.jks $R/var/lib/dbus/machine-id "${R:?}"/tmp/* "${R:?}"/run/*
: > $R/etc/machine-id                              # 首次启动生成
# fontconfig 的缓存里有生成时刻的目录时间戳，每次构建都不一样（包集合里有了字体和图形会话之后才有这些文件）：
# 和 stageA 的 mkrootfs.sh 一样删掉，第一次用到字体时自己重建
rm -rf "${R:?}"/var/cache/fontconfig/*
for f in $DBP/local/*/desc; do awk -v e="$EPOCH" 'p{print e;p=0;next} /^%INSTALLDATE%/{p=1} {print}' "$f" > "$f.n" && mv "$f.n" "$f"; done
# 每个 desc 在“显式安装”（没有 %REASON%）和“作为依赖安装”（%REASON% = 1）两种情况下的 sha256：compare-tree.py 用它
# 确认与 stageA 的镜像不同的 desc 只差安装原因（--meta-order 时）。pacman 把 %REASON% 写在开头那几个固定字段
# （NAME … PACKAGER、SIZE；SIZE 为 0 时没有这一项）之后、其余字段之前；下面的自检保证这个假设成立
for f in $DBP/local/*/desc; do
  d=${f%/desc}; d=${d##*/}
  ex=$(awk 'skip > 0 { skip--; next } /^%REASON%$/ { skip = 2; next } { print }' "$f")
  printf '%s %s %s\n' "$d" "$(printf '%s\n\n' "$ex" | sha256sum | cut -d' ' -f1)" \
    "$(printf '%s\n\n' "$ex" | awk '
        /^%[A-Z]+%$/ && !done && $0 !~ /^%(NAME|VERSION|BASE|DESC|URL|ARCH|BUILDDATE|INSTALLDATE|PACKAGER|SIZE)%$/ { printf "%%REASON%%\n1\n\n"; done = 1 }
        { print }
        END { if (!done) printf "%%REASON%%\n1\n\n" }' | sha256sum | cut -d' ' -f1)"
done > $B/packages.desc-alt
# 自检：每个 desc 现在的内容必须正好是两种之一（否则上面对 %REASON% 位置的假设不成立，比较就不可信）
while read -r d ex dep; do
  now=$(sha256sum "$DBP/local/$d/desc" | cut -d' ' -f1)
  # shellcheck disable=SC1111  # 消息里的中文引号是有意的
  [ "$now" = "$ex" ] || [ "$now" = "$dep" ] || die "packages.desc-alt：$d 的 desc 不是“显式 / 依赖”两种形式之一"
done < $B/packages.desc-alt
DAYS=$((EPOCH/86400)); sed -i -E "s/^([^:]*:[^:]*:)[0-9]+:/\1$DAYS:/" $R/etc/shadow
find $R -xdev -print0 | xargs -0r touch -h -d "@$EPOCH"

log "生成清单"                                    # 同步数据库已经清掉：pacman -Q 对每个仓库的警告不看
S=$B/stage; rm -rf $S; mkdir -p $S /out
(cd $R && find . -xdev -printf '%M %U %G %s %T@ %p -> %l\n' | sort -k6) > $S/tree.list
(cd $R && find . -xdev -type f -print0 | sort -z | xargs -0 sha256sum) > $S/tree.sha256
{ echo "# name version (pacman -Q, root=$R)"; "${PM[@]}" -Q 2>/dev/null; } > $S/packages.manifest
"${PM[@]}" -Qqe 2>/dev/null | sort > $S/packages.explicit
# 锁以外的包（[psl] 的包和它们带进来的 ALARM 依赖）各自的文件：与 stageA 的镜像比较时用来解释“多出来的路径”
cut -d' ' -f1 $B/extra | while read -r pkg; do "${PM[@]}" -Ql "$pkg" 2>/dev/null | sed "s| $R/| /|"; done > $S/packages.extra-files
du -sh --apparent-size $R | cut -f1 > $S/rootfs.du
cp $B/etc-pacman.conf $B/packages.desc-alt $S/
cmp -s $S/etc-pacman.conf $R/etc/pacman.conf || die "etc-pacman.conf 不是镜像里最终的 /etc/pacman.conf"
FILES=()

if [ "$WITH_EXT4" = 1 ]; then
  log "mkfs.ext4 -d（固定 UUID / hash_seed / 时间；参数与 stageA 相同）"
  IMG=psl-rootfs-aarch64.ext4
  truncate -s "$ROOTFS_SIZE" $S/$IMG
  E2FSPROGS_FAKE_TIME=$EPOCH mkfs.ext4 -q -F -t ext4 -b 4096 -I 256 -L "$ROOTFS_LABEL" -U "$ROOTFS_UUID" \
    -E "hash_seed=$ROOTFS_UUID,lazy_itable_init=0,lazy_journal_init=0,root_owner=0:0" -d $R $S/$IMG
  E2FSPROGS_FAKE_TIME=$EPOCH e2fsck -fn $S/$IMG > $S/e2fsck.log 2>&1 || { cat $S/e2fsck.log; exit 1; }
  FILES+=("$IMG")
fi

log "mkfs.erofs + dm-verity 哈希树（用新根自己的 erofs-utils 和 veritysetup，在 chroot 里运行）"
EROFS=psl-rootfs-aarch64.erofs
VSALT=$(printf 'psl-verity:%s' "$ROOTFS_RO_UUID" | sha256sum | cut -d' ' -f1)   # 固定盐值：镜像可复现
mkdir -p $R/.psl-src $R/.psl-out
mount --bind $R $R/.psl-src; mount --bind $S $R/.psl-out; mount --rbind /dev $R/dev; mount -t proc proc $R/proc
chroot $R mkfs.erofs --quiet -zlz4hc "-T$EPOCH" -U "$ROOTFS_RO_UUID" -L "$ROOTFS_RO_LABEL" \
  --exclude-path=.psl-src --exclude-path=.psl-out /.psl-out/$EROFS /.psl-src
chroot $R fsck.erofs /.psl-out/$EROFS > $S/fsck-erofs.log 2>&1 || { cat $S/fsck-erofs.log; exit 1; }
EROFS_DATA=$(stat -c %s $S/$EROFS)
chroot $R /usr/lib/psl/mkverity /.psl-out/$EROFS --salt "$VSALT" --uuid "$ROOTFS_RO_UUID" > $S/verity.info
umount $R/.psl-src $R/.psl-out $R/proc; umount -R -l $R/dev; rmdir $R/.psl-src $R/.psl-out
VROOT=$(sed -n 's/^root_hash=//p' $S/verity.info)
[ ${#VROOT} = 64 ] || { cat $S/verity.info; die "mkverity 没有给出 root hash"; }
FILES+=("$EROFS")
(cd $S && sha256sum "${FILES[@]}" packages.manifest tree.list tree.sha256 > SHA256SUMS)
{
  echo "built_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "source=repo repo=$NAME repo_db_sha256=$(sha256sum "/repo/$NAME.db" | cut -d' ' -f1)"
  if [ $SIGNED = 1 ]; then echo "repo_signed=1 fingerprint=$FPR"; else echo "repo_signed=0（未签名：[$NAME] 的包没有验签；镜像的 /etc/pacman.conf 里写明了）"; fi
  echo "pacman_sync_check=ok repos=$(echo $SYNCED | tr ' ' ',')"
  echo "targets=${REPO_TARGETS[*]}"
  echo "install_order=$ORDER"
  echo "source_date_epoch=$EPOCH"
  echo "image_version=$IMAGE_VERSION compat=$ROOTFS_COMPAT"
  echo "image_seq=$ROOTFS_SEQ"
  echo "min_initramfs_api=${ROOTFS_MIN_INITRAMFS_API:-0}"
  echo "packages=$(wc -l < $B/installed) locked=$(wc -l < $B/locked) repo=$(wc -l < $B/extra-repo) extra_alarm=$(wc -l < $B/extra-alarm)"
  echo "repo_packages=$(sed 's/ /-/' $B/extra-repo | xargs)"
  echo "extra_alarm_packages=$(sed 's/ /-/' $B/extra-alarm | xargs)"
  echo "preset_restored_files=$restored"
  echo "apparent_size=$(cat $S/rootfs.du)"
  if [ "$WITH_EXT4" = 1 ]; then echo "image_size=$ROOTFS_SIZE label=$ROOTFS_LABEL uuid=$ROOTFS_UUID"; else echo "ext4=0（没有生成 ext4；--ext4 才生成）"; fi
  echo "erofs_size=$(stat -c %s $S/$EROFS) erofs_data_size=$EROFS_DATA label=$ROOTFS_RO_LABEL uuid=$ROOTFS_RO_UUID"
  echo "verity_root_hash=$VROOT"
  echo "stock_modules=0 dev_autologin=$DEV"
  echo "e2fsprogs=$(pacman -Q e2fsprogs | cut -d' ' -f2) (host) erofs-utils=$("${PM[@]}" -Q erofs-utils 2>/dev/null | cut -d' ' -f2) (root)"
} > $S/build-info.txt

# 原子发布：内容相同的文件完全不动；不同的先写到同目录的临时名再 rename（已经打开旧文件的进程继续读到旧内容）
publish() {
  local src=$1 dst=$2 mode=$3 tmp
  if [ -f "$dst" ] && [ ! -L "$dst" ] && cmp -s "$src" "$dst"; then
    [ "$(stat -c %a "$dst")" = "$mode" ] || chmod "$mode" "$dst"
    return 0
  fi
  tmp="$(dirname "$dst")/.$(basename "$dst").new.$$"
  rm -f "$tmp"
  cp --sparse=always "$src" "$tmp"
  chmod "$mode" "$tmp"
  mv -f "$tmp" "$dst"
}
log "发布到 /out（原子替换；镜像先发布，SHA256SUMS 最后）"
rm -f /out/.*.new.*                                # 上次构建中途被打断留下的临时文件
if [ "$WITH_EXT4" != 1 ]; then
  # 这次没有生成 ext4：旧的 ext4 与新的 SHA256SUMS 对不上，去掉
  if [ -e /out/psl-rootfs-aarch64.ext4 ]; then log "去掉上一次构建留下的 ext4"; rm -f /out/psl-rootfs-aarch64.ext4 /out/e2fsck.log; fi
else
  publish $S/psl-rootfs-aarch64.ext4 /out/psl-rootfs-aarch64.ext4 444
  publish $S/e2fsck.log /out/e2fsck.log 644
fi
publish $S/$EROFS /out/$EROFS 444
for f in tree.list tree.sha256 packages.manifest packages.explicit packages.extra-files packages.desc-alt etc-pacman.conf rootfs.du fsck-erofs.log verity.info build-info.txt SHA256SUMS; do
  publish $S/$f /out/$f 644
done
log "完成"
