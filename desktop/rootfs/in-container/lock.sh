#!/bin/bash
# psl-alarm-host 容器（--privileged）里：以 stageA 的锁定同步数据库和基础 rootfs 已装的包为准，
# 解析 packages.apps.txt 的依赖闭包（只算基础 rootfs 里还没有的），下载并写 packages.lock。
#   /src（desktop/rootfs，只读） /base（compositor out/rootfs，只读） /lockdb（stageA cache/rootfs-lock-db，只读）
#   /cache（desktop/cache，读写） /cache-ro/*（别的模块的包缓存，只读） /out
set -euo pipefail
log() { printf '[lock %s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
REPOS="core extra alarm"
MIRROR='http://mirror.archlinuxarm.org/$arch/$repo'
BASE=/base/psl-compositor-rootfs-aarch64.ext4
list() { sed -e 's/#.*//' "/src/packages.$1.txt" | xargs; }

pacman-key --init >/dev/null 2>&1; pacman-key --populate archlinuxarm >/dev/null 2>&1
mkdir -p /cache/pkg /tmp/db/sync /tmp/root /mnt/base
cp --sparse=always "$BASE" /tmp/base.ext4          # 基础镜像可能正被别的会话替换：先取一份再用
sha256sum /tmp/base.ext4 | cut -d' ' -f1 > /tmp/base.sha
mount -o loop,ro /tmp/base.ext4 /mnt/base
cp -a /mnt/base/usr/lib/psl/pacman/local /tmp/db/local
umount /mnt/base; rm -f /tmp/base.ext4
for r in $REPOS; do cp /lockdb/$r.db /tmp/db/sync/; done
# 软件源只留最新的一版：锁定的数据库里有的包已经下不到了。packages.late.txt 里的包从 extra 现在的数据库里取，
# 那份数据库存在 cache/late-db，删掉它才会取新的
LATE=$(list late)
if [ -n "$LATE" ]; then
  mkdir -p /cache/late-db /tmp/late /tmp/early
  if [ ! -s /cache/late-db/extra.db ]; then
    url=${MIRROR/\$arch/aarch64}; curl -fsSL -o /tmp/extra.db "${url/\$repo/extra}/extra.db"; cp /tmp/extra.db /cache/late-db/extra.db
  fi
  tar -xf /tmp/db/sync/extra.db -C /tmp/early
  for p in $LATE; do
    rm -rf /tmp/early/"$p"-[0-9]*
    tar -xf /cache/late-db/extra.db -C /tmp/late --wildcards "$p-[0-9]*"
  done
  (cd /tmp/early && tar -czf /tmp/db/sync/extra.db -- *); (cd /tmp/late && tar -czf /tmp/db/sync/late.db -- *)
fi
CONF=/tmp/pacman.conf
{ echo "[options]"; echo "Architecture = aarch64"; echo "SigLevel = Required DatabaseOptional"; echo "ParallelDownloads = 4"; echo "DisableDownloadTimeout"
  echo "CacheDir = /cache/pkg"; for d in /cache-ro/*; do [ -d "$d" ] && echo "CacheDir = $d"; done
  for r in $REPOS; do echo "[$r]"; echo "Server = $MIRROR"; done
  if [ -n "$LATE" ]; then echo "[late]"; echo "Server = ${MIRROR/\$repo/extra}"; fi; } > $CONF
P=(pacman --config "$CONF" --dbpath /tmp/db --root /tmp/root --noconfirm)
resolve() { [ $# -gt 0 ] || return 0; "${P[@]}" -Sp --needed --print-format '%r %n %v %f' "$@" | sed 's/^late /extra /' | sort -k2; }

A=$(list apps); B=$(list build)
log "解析：apps"; resolve $A > /tmp/r.apps
log "解析：build"; resolve $B > /tmp/r.build
log "下载缺的包（$(cat /tmp/r.apps /tmp/r.build | sort -u | wc -l) 个里缓存没有的）"
# shellcheck disable=SC2086
"${P[@]}" -Sw $A $B >/dev/null
find_pkg() { local d; for d in /cache/pkg /cache-ro/*; do [ -f "$d/$1" ] && { echo "$d/$1"; return; }; done; echo "缓存里没有 $1" >&2; exit 1; }
{
  echo "# 由 rootfs/relock.sh 于 $(date -u +%Y-%m-%dT%H:%M:%SZ) 生成。不要手改。"
  echo "# 基础：compositor 的测试 rootfs（$(grep -vc '^#' /base/packages.manifest) 个包）+ stageA 的锁定同步数据库"
  for r in $REPOS; do echo "#db $r $(sha256sum /lockdb/$r.db | cut -d' ' -f1)"; done
  [ -z "$LATE" ] || echo "#late-db extra $(sha256sum /cache/late-db/extra.db | cut -d' ' -f1) $LATE"
  echo "#base-packages $(grep -v '^#' /base/packages.manifest | awk 'NF {print $1" "$2}' | LC_ALL=C sort | sha256sum | cut -d' ' -f1)"
  echo "#toplevel apps $A"; echo "#toplevel build $B"
  echo "# set repo name version filename sha256"
  while read -r repo name ver file; do
    echo "apps $repo $name $ver $file $(sha256sum "$(find_pkg "$file")" | cut -d' ' -f1)"
  done < /tmp/r.apps
  while read -r repo name ver file; do
    grep -q " $name $ver " /tmp/r.apps && continue
    echo "build $repo $name $ver $file $(sha256sum "$(find_pkg "$file")" | cut -d' ' -f1)"
  done < /tmp/r.build
} > /out/packages.lock
log "锁文件：apps $(grep -c '^apps ' /out/packages.lock || true)，build $(grep -c '^build ' /out/packages.lock || true) 个包"
