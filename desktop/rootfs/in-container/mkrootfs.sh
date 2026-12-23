#!/bin/bash
# psl-alarm-host 容器（--privileged）里：在 compositor 的测试 rootfs（ext4）的副本上按 packages.lock 装三个应用和本目录的包。
#   /src（desktop/rootfs，只读） /base（compositor out/rootfs，只读） /lockdb（stageA 的锁定数据库，只读）
#   /repo（desktop/out/repo，只读） /cache /cache-ro/*（包缓存，只读） /out
set -euo pipefail
log() { printf '[mkrootfs %s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
REPOS="core extra alarm"; LOCK=/src/packages.lock
BASE=psl-compositor-rootfs-aarch64.ext4; IMG=psl-desktop-rootfs-aarch64.ext4

log "取基础镜像（compositor 的测试 rootfs）并校验"
cp --sparse=always /base/$BASE /tmp/root.ext4
base_sum=$(sha256sum /tmp/root.ext4 | cut -d' ' -f1)
# 基础镜像由别的会话重建，发布是整文件替换：拷到的这一份要和它旁边的 SHA256SUMS 对得上，对不上说明正好赶上替换
[ "$(grep " $BASE\$" /base/SHA256SUMS | cut -d' ' -f1)" = "$base_sum" ] || { log "基础镜像和它的 SHA256SUMS 不符（正在被重建？稍后重试）"; exit 1; }
for r in $REPOS; do
  [ "$(awk -v r=$r '$1=="#db" && $2==r {print $3}' $LOCK)" = "$(sha256sum /lockdb/$r.db | cut -d' ' -f1)" ] || { log "数据库 $r.db 与锁文件不符：重新 relock"; exit 1; }
done
# 基础 rootfs 由别的会话重建，包集合会变（比如 monado-pico 升了版本）。锁文件里记的基础包集合哈希只用来提示：
# 真正要求的是下面两条——锁定的包和基础镜像里已装的版本不冲突（挂载之后查），依赖能满足（pacman 安装时查）
want=$(awk '$1=="#base-packages"{print $2}' $LOCK)
got=$(grep -v '^#' /base/packages.manifest | awk 'NF {print $1" "$2}' | LC_ALL=C sort | sha256sum | cut -d' ' -f1)
[ "$want" = "$got" ] || log "提示：基础 rootfs 的包集合和解析锁文件时不同（照常构建；版本有冲突时会停下）"
files=()
while read -r set _ name ver file sum; do
  [ "$set" = apps ] || continue
  p=; for d in /cache/pkg /cache-ro/*; do [ -f "$d/$file" ] && { p="$d/$file"; break; }; done
  [ -n "$p" ] || { log "缓存里没有 ${file}：先运行 rootfs/relock.sh（要联网）"; exit 1; }
  echo "$sum  $p" | sha256sum -c --quiet -
  files+=("$p")
done < $LOCK
local_pkgs=("/repo/$(cat /repo/psl-desktop.current)" "/repo/$(cat /repo/psl-desktop-tests.current)")
( cd /repo && sha256sum -c --quiet SHA256SUMS )

log "挂载"
R=/mnt/r; mkdir -p $R; mount -o loop /tmp/root.ext4 $R
DBP=$R/usr/lib/psl/pacman
mount -t proc proc $R/proc; mount -t sysfs sys $R/sys; mount --rbind /dev $R/dev; mount -t tmpfs tmp $R/run; mount -t tmpfs tmp $R/tmp
cleanup() { umount -R $R/dev $R/proc $R/sys $R/run $R/tmp 2>/dev/null || true; umount $R 2>/dev/null || true; }
trap cleanup EXIT
pacman --root $R --dbpath $DBP -Q | sort > /tmp/before
while read -r set _ name ver file sum; do
  [ "$set" = apps ] || continue
  have=$(awk -v n="$name" '$1 == n {print $2}' /tmp/before)
  [ -z "$have" ] || [ "$have" = "$ver" ] || { log "基础 rootfs 里的 $name 是 $have，锁文件里是 $ver：重新 relock"; exit 1; }
done < $LOCK

# 完整性由锁文件的 sha256 保证（上面逐个核对过），所以这里按文件安装、不再验签
printf '[options]\nArchitecture = aarch64\nSigLevel = Never\n' > /tmp/pacman.conf
log "安装 ${#files[@]} 个锁定的包 + ${#local_pkgs[@]} 个本地包"
: > /tmp/pacman-install.log
pacman --config /tmp/pacman.conf --root $R --dbpath $DBP -U --noconfirm --needed "${files[@]}" >> /tmp/pacman-install.log 2>&1 \
  || { tail -n 60 /tmp/pacman-install.log; exit 1; }
pacman --config /tmp/pacman.conf --root $R --dbpath $DBP -U --noconfirm "${local_pkgs[@]}" >> /tmp/pacman-install.log 2>&1 \
  || { tail -n 60 /tmp/pacman-install.log; exit 1; }
cp /tmp/pacman-install.log /out/pacman-install.log
grep -iE 'error|warning' /tmp/pacman-install.log | grep -v 'could not get file information\|directory permissions differ' | head -n 20 >&2 || true

log "核对已安装集合 = 基础集合 ∪ 锁文件 ∪ 本地包"
pacman --root $R --dbpath $DBP -Q | sort > /tmp/after
{ for p in "${local_pkgs[@]}"; do pacman -Qp "$p"; done; awk '$1=="apps" {print $3" "$4}' $LOCK; cat /tmp/before; } \
  | awk '!seen[$1]++' | sort > /tmp/expected
diff -u /tmp/expected /tmp/after || { log "已安装集合与预期不同"; exit 1; }
for f in usr/bin/psl-spaced usr/bin/netsurf-gtk3 usr/bin/thunar usr/bin/foot usr/lib/systemd/user/psl-desktop.target \
         etc/psl/compositor/sway.d/50-psl-desktop.conf usr/lib/psl-desktop-tests/copro-sim-replay usr/lib/psl-copro-sim/shim.so \
         usr/bin/mako usr/bin/makoctl usr/bin/notify-send usr/bin/busctl usr/bin/flock usr/lib/psl-desktop/psl-notify-hook \
         usr/lib/psl-desktop/settings.sh usr/lib/psl-desktop/psl-settings-menu \
         usr/bin/psl-shell usr/share/psl/shell/icons/home.svg usr/lib/systemd/user/psl-shell.service usr/lib/psl-desktop/displays.sh \
         usr/lib/psl-desktop/psl-app-run etc/psl/desktop/desktop.env etc/psl/desktop/shell.conf etc/psl/compositor/sway.d/60-psl-shell.conf; do
  [ -e "$R/$f" ] || { log "镜像里没有 /$f"; exit 1; }
done
# 空间桌面默认不启用：基础镜像的启动行为不变
[ ! -e $R/usr/lib/systemd/user/psl-session.target.wants/psl-desktop.target ] || { log "psl-desktop.target 不应当默认启用"; exit 1; }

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
{ echo "built_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)"; echo "base=compositor/out/rootfs/$BASE"; echo "base_sha256=$base_sum"
  echo "packages=$(wc -l < /tmp/after) added=$(wc -l < /out/packages.added)"; echo "apparent_size=$(cat /tmp/du)"; } > /out/build-info.txt
( cd /out && sha256sum $IMG packages.manifest > SHA256SUMS )
cat /out/build-info.txt >&2
