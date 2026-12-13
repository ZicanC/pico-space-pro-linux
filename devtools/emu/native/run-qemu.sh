#!/bin/bash
# psl emu 原生运行方式（runner=native）的包装脚本：psl/emu.py 在新会话里后台启动
#   run-qemu.sh <实例目录> <套接字目录> <qemu 可执行文件> [参数…]
# QEMU 的参数全部由 psl/emu.py 拼好原样传进来（与容器里的 emu/in-container/run-qemu.sh 对应），这里只做三件事：
#   1. 记下这次用的 QEMU 版本（<实例目录>/qemu.started）和 QEMU 的进程号（<套接字目录>/qemu.child）；
#   2. 把 TERM/INT/HUP 转给 QEMU；
#   3. QEMU 退出时把退出码写进 <实例目录>/qemu.exit，删掉套接字。
set -u
[ $# -ge 3 ] || { echo "用法: run-qemu.sh <实例目录> <套接字目录> <qemu> [参数…]" >&2; exit 2; }
state=$1
run=$2
shift 2
rm -f "$state/qemu.exit"
printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$("$1" --version 2>/dev/null | head -1)" > "$state/qemu.started"

"$@" &
QPID=$!
echo "$QPID" > "$run/qemu.child"
trap 'kill -TERM "$QPID" 2>/dev/null || true' TERM INT HUP

rc=0
while :; do
  wait "$QPID"
  rc=$?
  # wait 被信号打断时 QEMU 可能还在运行：继续等它真正退出
  kill -0 "$QPID" 2>/dev/null || break
done
printf '%s %s\n' "$rc" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$state/qemu.exit"
rm -f "$run"/*.sock "$run/qemu.child"
exit "$rc"
