#!/bin/bash
# vrun.sh：Builder VM 里“docker run”的替身（M5.8）。在虚拟机里运行，不在宿主上运行。
#
#   vrun.sh [--root 目录] [--privileged] [-v 源:目标[:ro]]... [-e 名=值]... [-w 目录] -- 命令 参数…
#
# 每次运行一个新的挂载命名空间（sudo unshare -m）：-v 的绑定挂载只在这次运行里可见，跑完自动消失，
# 同一台虚拟机里同时跑的别的作业看不到，也互不干扰。
#   不带 --root：在虚拟机自己的系统里运行（工具链是 Builder VM 的），以用户 psl 运行；
#                --privileged 时以 root 运行。挂载点（例如 /src /out）在根目录下按需建成空目录。
#   --root 目录：把这个目录当作容器镜像：overlayfs（下层 = 目录，只读；上层 = 这次运行的临时目录，跑完删掉），
#                和 Docker 容器一样，命令对根文件系统的改动不会留下来。在里面以 root 运行，环境变量只有
#                PATH/HOME/TERM 和 -e 给的；挂好 /proc /sys /dev（rbind，含 /dev/shm），/etc/resolv.conf
#                换成虚拟机的（和 Docker 一样）。/tmp、/run 不另挂 tmpfs（Docker 也不挂），写进 overlay 的上层，
#                所以大文件放 /tmp 不占内存。
# 源路径是虚拟机里的路径（WORK 在 /psl/src，只读；作业输出 $PSL_OUT 可写）。
set -euo pipefail
if [ "${1:-}" != --inner ]; then
  exec sudo -n unshare --mount --propagation private -- /bin/bash "$(readlink -f "$0")" --inner "$(id -u)" "$(id -g)" "$@"
fi
shift; RUID=$1 RGID=$2; shift 2
ROOT=/ PRIV=0 WD='' MOUNTS=() ENVS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --root) ROOT=$2; shift 2 ;;
    --privileged) PRIV=1; shift ;;
    -v) MOUNTS+=("$2"); shift 2 ;;
    -e) ENVS+=("$2"); shift 2 ;;
    -w) WD=$2; shift 2 ;;
    --) shift; break ;;
    *) echo "vrun: 不认识的参数 $1" >&2; exit 2 ;;
  esac
done
[ $# -gt 0 ] || { echo "vrun: 缺少命令" >&2; exit 2; }

R=
TMPD=
cleanup() {
  [ -n "$TMPD" ] || return 0
  umount -R -l "$TMPD/merged" 2>/dev/null || true
  # 还有挂载（例如 -v 的输出目录）留在下面时绝不 rm -rf
  if grep -q "^$TMPD/" < <(findmnt -rn -o TARGET); then echo "vrun: $TMPD 下还有挂载，没有删除" >&2; return 0; fi
  rm -rf "$TMPD"
}
trap cleanup EXIT
if [ "$ROOT" != / ]; then
  [ -d "$ROOT/usr" ] || { echo "vrun: $ROOT 不像一个根文件系统" >&2; exit 2; }
  mkdir -p /var/cache/psl/build/vrun
  TMPD=$(mktemp -d /var/cache/psl/build/vrun/run.XXXXXX)
  mkdir -p "$TMPD/upper" "$TMPD/work" "$TMPD/merged"
  mount -t overlay overlay -o "lowerdir=$ROOT,upperdir=$TMPD/upper,workdir=$TMPD/work" "$TMPD/merged"
  R=$TMPD/merged
  mkdir -p "$R/proc" "$R/sys" "$R/dev" "$R/run" "$R/tmp"
  mount -t proc proc "$R/proc"
  mount -t sysfs sys "$R/sys"
  mount -t cgroup2 cgroup2 "$R/sys/fs/cgroup" 2>/dev/null || true     # Docker --privileged 也给（systemd-nspawn 要）
  mount --rbind /dev "$R/dev"; mount --make-rslave "$R/dev"
  rm -f "$R/etc/resolv.conf"; cat /etc/resolv.conf > "$R/etc/resolv.conf"
  echo psl-builder > "$R/etc/hostname"
fi
for m in ${MOUNTS[@]+"${MOUNTS[@]}"}; do
  src=${m%%:*}; rest=${m#*:}; dst=${rest%%:*}; opt=; [ "$rest" = "$dst" ] || opt=${rest#*:}
  [ -e "$src" ] || { echo "vrun: 挂载源不存在：$src" >&2; exit 2; }
  if [ -d "$src" ]; then mkdir -p "$R$dst"; else mkdir -p "$(dirname "$R$dst")"; [ -e "$R$dst" ] || : > "$R$dst"; fi
  mount --bind "$src" "$R$dst"
  [ "$opt" != ro ] || mount -o remount,bind,ro "$R$dst"
done

if [ -n "$R" ]; then
  envv=(PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/root TERM="${TERM:-dumb}" ${ENVS[@]+"${ENVS[@]}"})
  set +e
  chroot "$R" /usr/bin/env -i "${envv[@]}" /bin/sh -c 'cd "${1:-/}" && shift && exec "$@"' sh "${WD:-/}" "$@"
  rc=$?
  exit $rc
fi
# 虚拟机自己的系统
envv=(PSL_IN_BUILDER=1 ${ENVS[@]+"${ENVS[@]}"})
set +e
if [ "$PRIV" = 1 ]; then
  (cd "${WD:-$PWD}" && exec env "${envv[@]}" "$@")
else
  (cd "${WD:-$PWD}" && exec setpriv --reuid="$RUID" --regid="$RGID" --init-groups env HOME=/home/psl USER=psl LOGNAME=psl "${envv[@]}" "$@")
fi
exit $?
