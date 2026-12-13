#!/bin/bash
# 阶段 A 在 Builder VM 里的构建作业（M5.8）。由宿主上的脚本经 psl builder job 运行，不要直接运行：
#   当前目录 /psl/src = WORK（只读），$PSL_OUT 可写（宿主用 --collect 取回），PSL_IN_BUILDER=1。
# 每个作业照原来的 docker run 摆好同样的挂载点（vrun.sh），然后原样运行原来的 in-container 脚本。
#
#   job.sh kernel <版本> [变体]          测试内核：虚拟机自己的工具链（GCC 16），构建树在缓存盘
#                                         /var/cache/psl/build/stagea-kbuild（相当于 docker 卷 psl-stagea-kbuild）
#   job.sh rootfs <build|relock|relock-keep> <PSL_DEV_AUTOLOGIN>
#                                         rootfs：引导环境是锁定的 Arch Linux ARM tarball 解开的目录（相当于
#                                         docker import 的 psl-alarm-host 镜像），每次运行一层新的 overlay
#   job.sh initramfs [stock]             initramfs：Debian 快照（initramfs.conf）debootstrap 出的 chroot
#   job.sh alarm [--out|--out-local 容器路径] [--copy WORK 下的路径:容器路径] [-v WORK 下的路径:容器路径[:ro]]... [-e 名=值]... -- 命令…
#                                         在 psl-alarm-host 的替身里运行任意命令（QEMU 素材、psl-tool 单元测试）
set -euo pipefail
: "${PSL_OUT:?由 psl builder job 运行}"
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
S=/psl/src/stageA
B=/var/cache/psl/build/stagea
VRUN="bash $HERE/vrun.sh"
log() { printf '[stageA-job %s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
die() { log "错误: $*"; exit 1; }
# 删掉的文件在宿主上不会自动还回空间（缓存盘是稀疏文件）：每个作业结束时 fstrim（磁盘是 discard=unmap）
trap 'sudo -n fstrim /var/cache/psl >/dev/null 2>&1 || true' EXIT
mkdir -p "$B" 2>/dev/null || { sudo -n mkdir -p "$B"; sudo -n chown "$(id -u):$(id -g)" "$B"; }

toolchain() { { echo "builder_kernel=$(uname -r)"; pacman -Q gcc binutils glibc clang lld e2fsprogs 2>/dev/null; } > "$1"; }

# 锁定的引导 tarball 解开成目录（只做一次，按 sha256 命名）。宿主已经核对过签名和 md5（fetch-bootstrap.sh），
# 这里再核对一遍 sha256 与 bootstrap.lock 一致
alarm_root() {
  local want t d
  want=$(sed -n 's/^ALARM_TARBALL_SHA256=//p' "$S/rootfs/bootstrap.lock")
  t=$S/cache/bootstrap/ArchLinuxARM-aarch64-latest.tar.gz
  d=$B/alarm-host-${want:0:12}
  if [ ! -f "$d.ok" ]; then
    [ -f "$t" ] || die "没有 $t（宿主先运行 rootfs/fetch-bootstrap.sh）"
    log "核对并解开引导 tarball（第一次，约 1 分钟）"
    [ "$(sha256sum "$t" | cut -d' ' -f1)" = "$want" ] || die "引导 tarball 的 sha256 与 rootfs/bootstrap.lock 不符"
    sudo -n rm -rf "$d" "$d.tmp"; sudo -n mkdir -p "$d.tmp"
    sudo -n bsdtar -xpf "$t" -C "$d.tmp" --numeric-owner
    sudo -n mv "$d.tmp" "$d"; echo "$want" | sudo -n tee "$d.ok" >/dev/null
  fi
  echo "$d"
}

cmd_kernel() {
  local v=${1:?版本} var=${2:-} kb=/var/cache/psl/build/stagea-kbuild
  mkdir -p "$kb"
  log "测试内核 $v ${var:+变体 $var }：$(gcc --version | head -n1)，$(nproc) CPU，构建树 $kb"
  $VRUN -v "$S/kernel-test:/src:ro" -v "$S/cache:/cache:ro" -v "$kb:/build" -v "$PSL_OUT:/out" \
    -- /src/in-container-build.sh "$v" "$var"
}

cmd_rootfs() {
  local mode=${1:?模式} autologin=${2:-1} root c f
  root=$(alarm_root)
  # 可写的 /cache（docker 里是 stageA/cache 本身）：包缓存和锁定的数据库放在缓存盘上，从 WORK 补齐
  c=$B/cache
  sudo -n mkdir -p "$c/pkg" "$c/rootfs-lock-db" "$c/localpkg"
  sudo -n rsync -a --ignore-existing "$S/cache/pkg/" "$c/pkg/"
  [ ! -d "$S/cache/rootfs-lock-db" ] || sudo -n rsync -a --delete "$S/cache/rootfs-lock-db/" "$c/rootfs-lock-db/"
  sudo -n rsync -a --delete "$S/cache/localpkg/" "$c/localpkg/"
  mkdir -p "$PSL_OUT/rootfs"
  log "rootfs $mode：引导环境 $root（overlay），PSL_DEV_AUTOLOGIN=$autologin"
  $VRUN --root "$root" -v "$S/rootfs:/src:ro" -v "$c:/cache" -v "$PSL_OUT/rootfs:/out" \
    -e PSL_DEV_AUTOLOGIN="$autologin" -- /src/in-container/mkrootfs.sh "$mode"
  # 缓存里多出来的（镜像站补下载的包、relock 刷新的数据库）交给宿主放回 stageA/cache
  mkdir -p "$PSL_OUT/cache/pkg"
  for f in "$c"/pkg/*; do [ -e "$S/cache/pkg/${f##*/}" ] || cp "$f" "$PSL_OUT/cache/pkg/"; done
  if [ "$mode" = relock ]; then mkdir -p "$PSL_OUT/cache/rootfs-lock-db"; cp "$c"/rootfs-lock-db/*.db "$PSL_OUT/cache/rootfs-lock-db/"; fi
  toolchain "$PSL_OUT/rootfs/builder-toolchain.txt"
}

# Debian 快照（initramfs.conf 的 DEBIAN_SUITE / DEBIAN_SNAPSHOT）debootstrap 出来的 chroot，相当于 debian 镜像；只做一次
debian_root() {
  local suite snap d mirror
  suite=$(sed -n 's/^DEBIAN_SUITE=//p' "$S/initramfs/initramfs.conf")
  snap=$(sed -n 's/^DEBIAN_SNAPSHOT=//p' "$S/initramfs/initramfs.conf")
  d=$B/debian-$suite-$snap
  if [ ! -f "$d.ok" ]; then
    command -v debootstrap >/dev/null || die "Builder VM 里没有 debootstrap（devtools/builder/packages.txt 要加 debootstrap、debian-archive-keyring）"
    [ -f /usr/share/keyrings/debian-archive-keyring.gpg ] || die "Builder VM 里没有 debian-archive-keyring"
    mirror=http://snapshot.debian.org/archive/debian/$snap/
    log "debootstrap $suite（$mirror，minbase，第一次，几分钟）"
    sudo -n rm -rf "$d" "$d.tmp"
    # 日志写在 psl 自己可写的缓存目录（$B）里，重定向本来就不需要 sudo
    # shellcheck disable=SC2024
    sudo -n debootstrap --variant=minbase --arch=arm64 --keyring=/usr/share/keyrings/debian-archive-keyring.gpg \
      "$suite" "$d.tmp" "$mirror" > "$B/debootstrap-$suite-$snap.log" 2>&1 || { tail -30 "$B/debootstrap-$suite-$snap.log" >&2; die "debootstrap 失败"; }
    sudo -n mv "$d.tmp" "$d"; echo "$mirror" | sudo -n tee "$d.ok" >/dev/null
  fi
  echo "$d"
}

# initramfs：原来的 in-container/build.sh 原样运行（它自己按快照 apt-get 装 busybox-static、e2fsck-static、gcc…）。
# stock 时宿主已经把原厂 init_boot 和 AOSP 工具放到 WORK 下的暂存目录 stageA/cache/.builder-stock/（虚拟机看不到
# WORK 外面的链接目标）
cmd_initramfs() {
  local root args=()
  root=$(debian_root)
  mkdir -p "$PSL_OUT"
  if [ "${1:-}" = stock ]; then
    args+=(-v "$S/cache/.builder-stock/init_boot:/stock:ro" -v "$S/cache/.builder-stock/tools:/tools:ro")
  else
    mkdir -p "$B/empty"; args+=(-v "$B/empty:/tools:ro")
  fi
  log "initramfs：$root（overlay）${1:+，合并原厂 init_boot（仅本地）}"
  $VRUN --root "$root" -v "$S/initramfs:/src:ro" -v "$PSL_OUT:/out" "${args[@]}" -- /src/in-container/build.sh
}

cmd_alarm() {
  local args=() root lo='' rc cp_src='' cp_dst='' cp_loc='' f
  while [ $# -gt 0 ] && [ "$1" != -- ]; do
    case "$1" in
      --out) args+=(-v "$PSL_OUT:$2"); shift 2 ;;
      # WORK 里的目录先复制到缓存盘上再可写地挂进去（9p 共享上的文件做 loop 设备读出来不对：veritysetup、loop 挂载会失败）；
      # 跑完把新出现或改动了的文件拷到 $PSL_OUT（宿主再取回原处），相当于 docker 里可写的 -v
      --copy) cp_src=/psl/src/${2%%:*}; cp_dst=${2#*:}; cp_loc=$B/copy.$$; sudo -n rm -rf "$cp_loc"; mkdir -p "$cp_loc"
              cp -a --sparse=always "$cp_src/." "$cp_loc/"; args+=(-v "$cp_loc:$cp_dst"); shift 2 ;;
      # 输出目录先放在缓存盘上（9p 共享上的软链接读不了 xattr，mkfs.erofs 会失败），跑完再整体拷到 $PSL_OUT
      --out-local) lo=$B/out-local.$$; sudo -n rm -rf "$lo"; mkdir -p "$lo"; args+=(-v "$lo:$2"); shift 2 ;;
      -v) args+=(-v "/psl/src/$2"); shift 2 ;;
      -e) args+=(-e "$2"); shift 2 ;;
      *) die "alarm：不认识的参数 $1" ;;
    esac
  done
  [ "${1:-}" = -- ] && shift
  # Docker Desktop 的内核把这些编进了内核；虚拟机（Arch 的内核）里是模块，容器里的工具（mount.erofs、veritysetup）
  # 看 /proc/filesystems、/proc/misc 判断有没有，没加载就退回 erofsfuse 之类的路
  sudo -n modprobe -a erofs dm_mod dm_verity loop overlay 2>/dev/null || true
  root=$(alarm_root)
  $VRUN --root "$root" ${args[@]+"${args[@]}"} -- "$@" && rc=0 || rc=$?
  if [ -n "$cp_loc" ]; then
    if [ "$rc" = 0 ] || [ "$rc" = 1 ]; then
      for f in $(cd "$cp_loc" && ls -A); do
        [ -f "$cp_src/$f" ] && cmp -s "$cp_loc/$f" "$cp_src/$f" && continue
        sudo -n cp -a --no-preserve=ownership --sparse=always "$cp_loc/$f" "$PSL_OUT/"
      done
    fi
    sudo -n rm -rf "$cp_loc"
  fi
  if [ -n "$lo" ]; then
    # 一项一项地拷：拷完一项就删掉、fstrim，宿主上同时只多占一份（QEMU 素材有十几 GiB）
    if [ "$rc" = 0 ]; then
      for f in $(cd "$lo" && ls -A); do
        sudo -n cp -a --no-preserve=ownership --sparse=always "$lo/$f" "$PSL_OUT/" || { rc=$?; break; }
        sudo -n rm -rf "${lo:?}/$f"; sudo -n fstrim /var/cache/psl >/dev/null 2>&1 || true
      done
    fi
    sudo -n rm -rf "$lo"
  fi
  return "$rc"
}

case "${1:-}" in
  kernel|rootfs|initramfs|alarm) c=$1; shift; "cmd_$c" "$@" ;;
  *) sed -n '2,/^set -euo/{/^set -euo/!p;}' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
