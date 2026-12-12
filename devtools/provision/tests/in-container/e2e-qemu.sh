#!/bin/bash
# 在带 qemu-system-aarch64 的容器（psl-emu-qemu）里启动一次，串口输出写进日志。由 ../qemu-e2e.sh 调用。
# 做法与 stageA initramfs/test/in-container/qemu-tests.sh 的 run_test 相同：virt 机型、TCG、virtio-blk、
# snapshot=on（不改磁盘文件）、initrd = 伪 vendor_boot ramdisk + PSL initramfs（+ 额外 cpio）直接拼接。
#   /w    : 工作目录（只读）：Image、rd（已拼好的 initrd）、disk.img（GPT 盘，分区名 super）、可选的 input（串口输入）
#   /logs : 日志目录（可写）
# 用法: e2e-qemu.sh <日志文件名> <超时秒> <内核 cmdline> [等到串口出现这个正则才喂输入]
# 退出码: qemu 的退出码（124 = 超时）
set -uo pipefail
NAME=$1; TO=$2; CMD=$3; WAIT_RE=${4:-}
LOG=/logs/$NAME; W=/tmp/q; mkdir -p $W
echo "qemu: $(qemu-system-aarch64 --version | head -1)" >&2
QEMU=(qemu-system-aarch64 -M virt -cpu max -smp 4 -m 2048 -accel "tcg,thread=multi" -display none -serial stdio
      -monitor none -nic none -no-reboot -kernel /w/Image -initrd /w/rd -append "$CMD"
      -drive "file=/w/disk.img,format=raw,if=none,snapshot=on,id=d0" -device "virtio-blk-pci,drive=d0,romfile=")
: > "$LOG"
if [ -f /w/input ]; then
  rm -f $W/fifo; mkfifo $W/fifo
  # 等登录后的提示符出现再喂命令（最多等到超时）；qemu 退出后立刻结束喂数据的进程
  ( n=0
    while ! grep -aqE -- "$WAIT_RE" "$LOG" 2>/dev/null; do sleep 2; n=$((n+2)); [ $n -ge "$TO" ] && exec sleep 3600; done
    sleep 3; cat /w/input; exec sleep 3600 ) > $W/fifo &
  feeder=$!
  timeout "$TO" "${QEMU[@]}" < $W/fifo > "$LOG" 2>&1; rc=$?
  pkill -P $feeder 2>/dev/null; kill $feeder 2>/dev/null; wait $feeder 2>/dev/null
else
  timeout "$TO" "${QEMU[@]}" < /dev/null > "$LOG" 2>&1; rc=$?
fi
# 去掉回车、NUL 和 ESC 控制序列，日志保持纯文本
# （OSC：ESC ] … BEL 或 ESC \\，systemd/bash 用它标记命令的起止；CSI：ESC [ … 字母）
tr -d '\r\000' < "$LOG" | sed 's/\x1b\][^\x07\x1b]*\(\x07\|\x1b\\\)//g; s/\x1b\[[0-9;?]*[A-Za-z]//g; s/\x1b[()][A-Za-z0-9]//g' \
  | tr -d '\033\007' > $W/l && cat $W/l > "$LOG"
exit $rc
