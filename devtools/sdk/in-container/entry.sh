#!/bin/bash
# PSL SDK 容器入口（镜像里在 /opt/psl-sdk/entry.sh）：把用户 psl 映射成宿主用户的 uid/gid，再以 psl 身份运行命令。
#
# 只在需要时启用：run_in_sdk 在 Linux 宿主且宿主 uid 不是 1000（或设了 PSL_SDK_FORCE_UID，测试用）时，以 root 启动容器，
# 传 PSL_HOST_UID / PSL_HOST_GID，并用 --entrypoint 指向本文件。macOS / Docker Desktop 的默认路径不经过这里
# （容器直接以 -u psl 运行，virtiofs 本来就把文件映射成宿主用户）。
#
# 做的事：PSL_HOST_UID/GID 与 psl 现在的不同时，groupmod -o -g / usermod -o -u（-o 允许与镜像里已有的 id 重复），
# 修正 /home/psl 和（没有挂载时的）/work 的属主；然后 setpriv --reuid psl --regid psl --init-groups 降权
# （带上 wheel 等附加组，所以免密 sudo 照常可用），HOME=/home/psl，exec 命令。
# 结果：容器里 psl 写进绑定挂载的文件在 Linux 宿主上属于宿主用户；宿主上 0600 的开发密钥 psl 也能读。
set -euo pipefail
[ $# -gt 0 ] || set -- bash -l
if [ "$(id -u)" != 0 ]; then
  exec "$@"                       # 不是以 root 启动的：没法改 uid，原样运行
fi
want_u=${PSL_HOST_UID:-}
want_g=${PSL_HOST_GID:-}
case "$want_u$want_g" in
  *[!0-9]*) echo "psl-sdk entry.sh: PSL_HOST_UID/PSL_HOST_GID 必须是数字（'$want_u' '$want_g'）" >&2; exit 2;;
esac
changed=
if [ -n "$want_g" ] && [ "$want_g" != "$(id -g psl)" ]; then
  groupmod -o -g "$want_g" psl
  changed=1
fi
if [ -n "$want_u" ] && [ "$want_u" != "$(id -u psl)" ]; then
  other=$(getent passwd "$want_u" | cut -d: -f1 || true)
  if [ -n "$other" ] && [ "$other" != psl ]; then
    echo "psl-sdk entry.sh: 警告: uid $want_u 在镜像里已属于 $other（-o 允许重复，但 sudo/ls 可能把它显示成 $other）" >&2
  fi
  usermod -o -u "$want_u" psl
  changed=1
fi
if [ -n "$changed" ]; then
  chown -R psl:psl /home/psl
  if [ -d /work ] && ! mountpoint -q /work; then chown psl:psl /work; fi
fi
if [ -t 0 ]; then chown psl "$(tty)" 2>/dev/null || true; fi
export HOME=/home/psl USER=psl LOGNAME=psl
unset PSL_HOST_UID PSL_HOST_GID
exec setpriv --reuid=psl --regid=psl --init-groups -- "$@"
