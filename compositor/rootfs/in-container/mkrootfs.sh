#!/bin/bash
# psl-alarm-host 容器（--privileged）里：在 stageA rootfs（ext4）的副本上按 packages.lock 装图形会话的包和本地包。
#   /src（compositor/rootfs，只读） /base（stageA out/rootfs，只读） /lockdb（只读） /repo（compositor/out/repo，只读）
#   /copro-sim（devtools out/repo/psl，只读：psl-copro-sim 包） /cache /cache-stagea /cache-devtools  /out
set -euo pipefail
log() { printf '[mkrootfs %s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
REPOS="core extra alarm"; LOCK=/src/packages.lock
IMG=psl-compositor-rootfs-aarch64.ext4

log "校验基础镜像、锁定数据库和包"
( cd /base && grep ' psl-rootfs-aarch64.ext4$' SHA256SUMS | sha256sum -c --quiet - )
for r in $REPOS; do
  [ "$(awk -v r=$r '$1=="#db" && $2==r {print $3}' $LOCK)" = "$(sha256sum /lockdb/$r.db | cut -d' ' -f1)" ] || { log "数据库 $r.db 与锁文件不符：重新 relock"; exit 1; }
done
want=$(awk '$1=="#base-packages"{print $2}' $LOCK)
got=$(grep -v '^#' /base/packages.manifest | awk 'NF {print $1" "$2}' | LC_ALL=C sort | sha256sum | cut -d' ' -f1)
[ "$want" = "$got" ] || { log "stageA rootfs 的包集合变了：重新 relock"; exit 1; }
files=()
while read -r set _ _ _ file sum; do
  case "$set" in \#*|build) continue;; esac
  p=; for d in /cache/pkg /cache-stagea /cache-devtools; do [ -f "$d/$file" ] && p="$d/$file"; done
  [ -n "$p" ] || { log "缓存里没有 $file"; exit 1; }
  echo "$sum  $p" | sha256sum -c --quiet -
  files+=("$p")
done < $LOCK
# 本目录的包按 <包名>.current 取（out/repo 里可能还留着 stageA 钉住的旧构建）
local_pkgs=("/repo/$(cat /repo/monado-pico.current)" "/repo/$(cat /repo/psl-compositor.current)" "/repo/$(cat /repo/psl-compositor-tests.current)"
            /copro-sim/psl-copro-sim-[0-9]*.pkg.tar.zst)
( cd /repo && sha256sum -c --quiet SHA256SUMS )

log "复制基础镜像并挂载"
cp --sparse=always /base/psl-rootfs-aarch64.ext4 /tmp/root.ext4
R=/mnt/r; mkdir -p $R; mount -o loop /tmp/root.ext4 $R
DBP=$R/usr/lib/psl/pacman
mount -t proc proc $R/proc; mount -t sysfs sys $R/sys; mount --rbind /dev $R/dev; mount -t tmpfs tmp $R/run; mount -t tmpfs tmp $R/tmp
cleanup() { umount -R $R/dev $R/proc $R/sys $R/run $R/tmp 2>/dev/null || true; umount $R 2>/dev/null || true; }
trap cleanup EXIT
pacman --root $R --dbpath $DBP -Q | sort > /tmp/before

# 完整性由锁文件的 sha256 保证（上面逐个核对过），所以这里按文件安装、不再验签
printf '[options]\nArchitecture = aarch64\nSigLevel = Never\n' > /tmp/pacman.conf
log "安装 ${#files[@]} 个锁定的包 + ${#local_pkgs[@]} 个本地包"
# 本地包不加 --needed：基础镜像里可能已经有同版本号的旧构建（stageA 预装了一份），这里总是换成 out/repo 里的当前构建
: > /tmp/pacman-install.log
if [ ${#files[@]} -gt 0 ]; then
  pacman --config /tmp/pacman.conf --root $R --dbpath $DBP -U --noconfirm --needed "${files[@]}" >> /tmp/pacman-install.log 2>&1 \
    || { tail -60 /tmp/pacman-install.log; exit 1; }
fi
pacman --config /tmp/pacman.conf --root $R --dbpath $DBP -U --noconfirm "${local_pkgs[@]}" >> /tmp/pacman-install.log 2>&1 \
  || { tail -60 /tmp/pacman-install.log; exit 1; }
grep -iE 'error|warning' /tmp/pacman-install.log | grep -v 'could not get file information\|directory permissions differ' | head -20 >&2 || true

log "核对已安装集合 = stageA 集合 ∪ 锁文件 ∪ 本地包"
pacman --root $R --dbpath $DBP -Q | sort > /tmp/after
{ for p in "${local_pkgs[@]}"; do pacman -Qp "$p"; done; awk '!/^#/ && $1!="build" {print $3" "$4}' $LOCK; cat /tmp/before; } \
  | awk '!seen[$1]++' | sort > /tmp/expected
diff -u /tmp/expected /tmp/after || { log "已安装集合与预期不同"; exit 1; }
chroot $R id -nG psl | tr ' ' '\n' | grep -x video >/dev/null || { log "psl 不在 video 组里"; exit 1; }
[ -L $R/usr/lib/systemd/system/multi-user.target.wants/psl-compositor.service ] || { log "psl-compositor.service 没有启用"; exit 1; }
chroot $R systemd-analyze verify /usr/lib/systemd/system/psl-compositor.service /usr/lib/systemd/system/psl-compositor-vt.service 2>&1 \
  | grep -E 'psl-compositor' >&2 && { log "psl-compositor 的单元文件有诊断"; exit 1; } || true

log "清理"
rm -rf $R/var/cache/pacman/pkg/* $R/var/log/pacman.log $R/var/lib/pacman/sync $DBP/sync/* $R/var/cache/ldconfig/aux-cache $R/etc/.pwd.lock
: > $R/etc/machine-id
{ echo "# name version (pacman -Q)"; cat /tmp/after; } > /out/packages.manifest.new
comm -13 /tmp/before /tmp/after > /out/packages.added.new
du -sh --apparent-size -x $R | cut -f1 > /tmp/du
cleanup; trap - EXIT
e2fsck -fy /tmp/root.ext4 > /out/e2fsck.log 2>&1 || [ $? -le 1 ] || { cat /out/e2fsck.log; exit 1; }
log "发布（先写临时名再 rename）"
cp --sparse=always /tmp/root.ext4 /out/.$IMG.new
chmod 444 /out/.$IMG.new
mv -f /out/.$IMG.new /out/$IMG
mv -f /out/packages.manifest.new /out/packages.manifest; mv -f /out/packages.added.new /out/packages.added
{ echo "built_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)"; echo "base_sha256=$(grep ' psl-rootfs-aarch64.ext4$' /base/SHA256SUMS | cut -d' ' -f1)"
  echo "packages=$(wc -l < /tmp/after) added=$(wc -l < /out/packages.added)"; echo "apparent_size=$(cat /tmp/du)"; } > /out/build-info.txt
( cd /out && sha256sum $IMG packages.manifest > SHA256SUMS )
cat /out/build-info.txt >&2
