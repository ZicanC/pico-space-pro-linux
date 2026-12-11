#!/bin/bash
# 在 stageA 的宿主镜像 psl-alarm-host（--privileged）里运行，由 psl sdk build 调用，不要直接运行。
#   /h/rootfs : stageA/out/rootfs（只读）
# 把 psl-rootfs-aarch64.ext4 只读 loop 挂载，整棵树打成 tar 流写到 stdout（宿主那边直接 docker import，不落盘）。
# 数字属主、权限、xattr（文件 capability）、ACL 都保留。日志和校验信息写 stderr。
# 用法: export-rootfs.sh <期望的 ext4 sha256>
set -euo pipefail
WANT=${1:?期望的 sha256}
IMG=/h/rootfs/psl-rootfs-aarch64.ext4
M=/mnt/psl-rootfs
log() { printf '[sdk-export %s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }

[ -f "$IMG" ] || { log "找不到 $IMG"; exit 1; }
log "校验 $(basename $IMG) 的 sha256（与 stageA/out/rootfs/SHA256SUMS 比对）"
GOT=$(sha256sum "$IMG" | cut -d' ' -f1)
[ "$GOT" = "$WANT" ] || { log "sha256 不符：记录 $WANT，实际 $GOT（stageA 可能正在重建 rootfs）"; exit 1; }

mkdir -p $M
# ro + noload：只读 loop 设备，不回放日志；卸载时 autoclear 自动释放 loop 设备
mount -o loop,ro,noload -t ext4 "$IMG" $M
trap 'umount $M 2>/dev/null || true' EXIT
log "已只读挂载（$(findmnt -rn -o SOURCE,OPTIONS $M | cut -d, -f1)）"
# 文件 capability 清单：宿主端导入后会在镜像里再列一次并比对，证明 xattr 没丢
getcap -r $M 2>/dev/null | sed "s|^$M||" | LC_ALL=C sort | sed 's/^/PSL-CAP /' >&2 || true
log "条目数 $(find $M -xdev | wc -l)，开始输出 tar 流"
tar -C $M --numeric-owner --xattrs --xattrs-include='*' --acls --one-file-system \
    --exclude=./lost+found -cf - .
umount $M; trap - EXIT
# 流的过程中镜像文件被改写（stageA 正在重建）就作废：再算一次 sha256。宿主导入后还会按 tree.sha256 逐文件核对内容
AFTER=$(sha256sum "$IMG" | cut -d' ' -f1)
[ "$AFTER" = "$WANT" ] || { log "导出过程中 $(basename $IMG) 变了（$AFTER）：stageA 可能正在重建，结果作废"; exit 1; }
log "tar 流结束；导出后再次核对 sha256 一致"
