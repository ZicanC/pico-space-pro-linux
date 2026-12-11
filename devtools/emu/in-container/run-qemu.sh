#!/bin/bash
# psl emu 容器的主进程（psl emu start 用 `docker run -d … bash /opt/psl-emu/run-qemu.sh <QEMU 参数…>` 启动）。
# QEMU 的参数全部由 psl/emu.py 拼好原样传进来，这里只做三件事：
#   1. 建 /run/psl-emu：串口（serial.sock）和监视器（monitor.sock）的 Unix 套接字放在容器自己的文件系统里，
#      不放在绑定挂载的 /emu 上（macOS 上 Docker Desktop 的文件共享不支持 Unix 套接字）；
#   2. 把 docker stop 的 SIGTERM 转给 QEMU（bash 当 PID 1 时不转发信号）；
#   3. QEMU 退出时把退出码写进 /emu/qemu.exit（容器删掉之后还能看到上次是怎么结束的）。
# 挂载约定：/emu 实例目录（读写；内核快照 kernel、initrd.img、root.qcow2 都在这里）、
#           /base rootfs 快照所在目录（只读，qcow2 的后备文件；没有快照时是 stageA/out/rootfs）、/share 9p 共享目录。
set -euo pipefail
[ $# -gt 0 ] || { echo "用法: run-qemu.sh <qemu 可执行文件> [参数…]" >&2; exit 2; }
mkdir -p /run/psl-emu
rm -f /run/psl-emu/serial.sock /run/psl-emu/monitor.sock /emu/qemu.exit
printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$(cat /etc/psl-emu-qemu-version 2>/dev/null || "$1" --version | head -1)" > /emu/qemu.started

"$@" &
QPID=$!
echo "$QPID" > /run/psl-emu/qemu.pid
trap 'kill -TERM "$QPID" 2>/dev/null || true' TERM INT HUP

rc=0
while :; do
  set +e
  wait "$QPID"
  rc=$?
  set -e
  # wait 被信号打断时 QEMU 可能还在运行：继续等它真正退出
  kill -0 "$QPID" 2>/dev/null || break
done
printf '%s %s\n' "$rc" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > /emu/qemu.exit
exit "$rc"
