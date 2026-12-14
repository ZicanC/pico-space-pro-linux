#!/bin/bash
# 启动一次 QEMU，串口输出写进日志。由 ../qemu-e2e.sh 调用：默认直接在宿主上跑（原生 qemu-system-aarch64），
# PSL_PROVISION_RUNNER=docker 时在带 qemu-system-aarch64 的容器（psl-emu-qemu）里。
# 做法与 stageA initramfs/test/in-container/qemu-tests.sh 的 run_test 相同：virt 机型、TCG、virtio-blk、
# snapshot=on（不改磁盘文件）、initrd = 伪 vendor_boot ramdisk + PSL initramfs（+ 额外 cpio）直接拼接。
#   /w    : 工作目录（只读）：Image、rd（已拼好的 initrd）、disk.img（GPT 盘，分区名 super）、可选的 input（串口输入）
#   /logs : 日志目录（可写）
# 在宿主上跑时用环境变量换掉容器里的路径和程序：E2E_W（代替 /w）、E2E_LOGS（代替 /logs）、E2E_QEMU、E2E_TIMEOUT。
# 用法: e2e-qemu.sh <日志文件名> <超时秒> <内核 cmdline> [等到串口出现这个正则才喂输入]
# 退出码: qemu 的退出码（124 = 超时）
set -uo pipefail
NAME=$1; TO=$2; CMD=$3; WAIT_RE=${4:-}
IN=${E2E_W:-/w}; QEMU_BIN=${E2E_QEMU:-qemu-system-aarch64}; TMO=${E2E_TIMEOUT:-timeout}
LOG=${E2E_LOGS:-/logs}/$NAME; W=$(mktemp -d "${TMPDIR:-/tmp}/psl-e2e-q.XXXXXX")
trap 'rm -rf "$W"' EXIT
echo "qemu: $("$QEMU_BIN" --version | head -1)" >&2
QEMU=("$QEMU_BIN" -M virt -cpu max -smp 4 -m 2048 -accel "tcg,thread=multi" -display none -serial stdio
      -monitor none -nic none -no-reboot -kernel "$IN/Image" -initrd "$IN/rd" -append "$CMD"
      -drive "file=$IN/disk.img,format=raw,if=none,snapshot=on,id=d0" -device "virtio-blk-pci,drive=d0,romfile=")
: > "$LOG"
if [ -f "$IN/input" ]; then
  rm -f "$W/fifo"; mkfifo "$W/fifo"
  # 等登录后的提示符出现再喂命令（最多等到超时）；qemu 退出后立刻结束喂数据的进程
  ( n=0
    while ! grep -aqE -- "$WAIT_RE" "$LOG" 2>/dev/null; do sleep 2; n=$((n+2)); [ $n -ge "$TO" ] && exec sleep 3600; done
    sleep 3; cat "$IN/input"; exec sleep 3600 ) > "$W/fifo" &
  feeder=$!
  "$TMO" "$TO" "${QEMU[@]}" < "$W/fifo" > "$LOG" 2>&1; rc=$?
  pkill -P $feeder 2>/dev/null; kill $feeder 2>/dev/null; wait $feeder 2>/dev/null
else
  "$TMO" "$TO" "${QEMU[@]}" < /dev/null > "$LOG" 2>&1; rc=$?
fi
# 去掉回车、NUL 和 ESC 控制序列，日志保持纯文本
# （OSC：ESC ] … BEL 或 ESC \\，systemd/bash 用它标记命令的起止；CSI：ESC [ … 字母）。用 perl：macOS 的 sed 不认 \x1b
tr -d '\r\000' < "$LOG" | LC_ALL=C perl -pe 's/\x1b\][^\x07\x1b]*(\x07|\x1b\\)//g; s/\x1b\[[0-9;?]*[A-Za-z]//g; s/\x1b[()][A-Za-z0-9]//g' \
  | tr -d '\033\007' > "$W/l" && cat "$W/l" > "$LOG"
exit $rc
