#!/bin/bash
# psl-sdk 容器里（以 root 启动）：装构建依赖（按 packages.lock 核对 sha256），然后以 psl 用户对每个包目录跑 makepkg。
#   /work/compositor（只读）  /work/monado-pico、/work/pico-copro（只读）  /cache/pkg（只读）  /out（包输出）
# 参数：要构建的包目录名…
set -euo pipefail
log() { printf '[pkgs %s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
LOCK=/work/compositor/rootfs/packages.lock
need=(wayland-protocols)
files=()
for n in "${need[@]}"; do
  pacman -Q "$n" >/dev/null 2>&1 && continue
  # 先查本目录的锁文件；包已经进了 stageA rootfs 时（SDK 镜像可能还是按旧的包集合建的）查 stageA 的锁文件
  line=$(awk -v n="$n" '!/^#/ && $3==n {print $5, $6}' $LOCK)
  [ -n "$line" ] || line=$(awk -v n="$n" '!/^#/ && $2==n {print $4, $5}' /stagea-lock)
  [ -n "$line" ] || { log "两个锁文件里都没有 $n"; exit 1; }
  f=${line% *}; sum=${line#* }
  for d in /cache/pkg /cache-stagea /cache-devtools; do [ -f "$d/$f" ] && p="$d/$f"; done
  echo "$sum  $p" | sha256sum -c --quiet -
  files+=("$p")
done
if [ ${#files[@]} -gt 0 ]; then
  printf '[options]\nArchitecture = aarch64\nSigLevel = Never\n' > /tmp/pacman-local.conf   # 完整性已由锁文件的 sha256 保证
  pacman --config /tmp/pacman-local.conf -U --noconfirm --needed "${files[@]}" >/dev/null
  log "已装构建依赖：${need[*]}"
fi
B=/b; rm -rf $B; mkdir -p $B/c $B/build $B/srcdest $B/pkgdest
cp -a /work/compositor/pkgs /work/compositor/src /work/compositor/docs $B/c/
chown -R psl:psl $B
for name in "$@"; do
  log "makepkg：$name"
  ( cd $B/c/pkgs/$name && setpriv --reuid=psl --regid=psl --init-groups env HOME=/home/psl \
      PSL_WORK=/work PSL_JOBS="${JOBS:-3}" MAKEFLAGS="-j${JOBS:-3}" \
      BUILDDIR=$B/build SRCDEST=$B/srcdest PKGDEST=$B/pkgdest PKGEXT=.pkg.tar.zst \
      PACKAGER='PSL compositor build <psl@localhost>' SOURCE_DATE_EPOCH=1796926872 \
      makepkg --nodeps --force --noconfirm --skippgpcheck )
done
cp $B/pkgdest/*.pkg.tar.zst /out/
ls -l /out/*.pkg.tar.zst >&2
