#!/bin/bash
# psl-alarm-host 容器（--privileged）里：以 stageA 的锁定同步数据库和 stageA rootfs 已装的包为准，
# 解析 packages.{session,test,build}.txt 的依赖闭包（只算 rootfs 里还没有的），下载并写 packages.lock。
#   /src（compositor/rootfs，只读） /base（stageA out/rootfs，只读） /lockdb（stageA cache/rootfs-lock-db，只读）
#   /cache（compositor/cache，读写） /cache-stagea /cache-devtools（只读包缓存） /out
set -euo pipefail
log() { printf '[lock %s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
REPOS="core extra alarm"
MIRROR='http://mirror.archlinuxarm.org/$arch/$repo'
list() { sed -e 's/#.*//' "/src/packages.$1.txt" | xargs; }

pacman-key --init >/dev/null 2>&1; pacman-key --populate archlinuxarm >/dev/null 2>&1
mkdir -p /cache/pkg /tmp/db/sync /tmp/root /mnt/base
mount -o loop,ro /base/psl-rootfs-aarch64.ext4 /mnt/base
cp -a /mnt/base/usr/lib/psl/pacman/local /tmp/db/local
umount /mnt/base
for r in $REPOS; do cp /lockdb/$r.db /tmp/db/sync/; done
CONF=/tmp/pacman.conf
{ echo "[options]"; echo "Architecture = aarch64"; echo "SigLevel = Required DatabaseOptional"; echo "ParallelDownloads = 4"; echo "DisableDownloadTimeout"
  echo "CacheDir = /cache/pkg"; echo "CacheDir = /cache-stagea"; echo "CacheDir = /cache-devtools"
  for r in $REPOS; do echo "[$r]"; echo "Server = $MIRROR"; done; } > $CONF
P=(pacman --config "$CONF" --dbpath /tmp/db --root /tmp/root --noconfirm)
resolve() { "${P[@]}" -Sp --needed --print-format '%r %n %v %f' "$@" | sort -k2; }

S=$(list session); T=$(list test); B=$(list build)
log "解析：session"; resolve $S > /tmp/r.session
log "解析：session + test"; resolve $S $T > /tmp/r.all
log "解析：build"; resolve $B > /tmp/r.build
log "下载缺的包（$(cat /tmp/r.all /tmp/r.build | sort -u | wc -l) 个里缓存没有的）"
"${P[@]}" -Sw $S $T $B >/dev/null
find_pkg() { local d; for d in /cache/pkg /cache-stagea /cache-devtools; do [ -f "$d/$1" ] && { echo "$d/$1"; return; }; done; echo "缓存里没有 $1" >&2; exit 1; }
{
  echo "# 由 rootfs/relock.sh 于 $(date -u +%Y-%m-%dT%H:%M:%SZ) 生成。不要手改。"
  echo "# 基础：stageA rootfs（$(grep -vc '^#' /base/packages.manifest) 个包）+ stageA 的锁定同步数据库"
  for r in $REPOS; do echo "#db $r $(sha256sum /lockdb/$r.db | cut -d' ' -f1)"; done
  echo "#base-packages $(grep -v '^#' /base/packages.manifest | awk 'NF {print $1" "$2}' | LC_ALL=C sort | sha256sum | cut -d' ' -f1)"
  echo "#toplevel session $S"; echo "#toplevel test $T"; echo "#toplevel build $B"
  echo "# set repo name version filename sha256"
  while read -r repo name ver file; do
    if grep -q " $name $ver " /tmp/r.session; then set='session'; else set='test'; fi
    echo "$set $repo $name $ver $file $(sha256sum "$(find_pkg "$file")" | cut -d' ' -f1)"
  done < /tmp/r.all
  while read -r repo name ver file; do
    grep -q " $name $ver " /tmp/r.all && continue
    echo "build $repo $name $ver $file $(sha256sum "$(find_pkg "$file")" | cut -d' ' -f1)"
  done < /tmp/r.build
} > /out/packages.lock
log "锁文件：session $(grep -c '^session ' /out/packages.lock)，test $(grep -c '^test ' /out/packages.lock)，build $(grep -c '^build ' /out/packages.lock) 个包"
