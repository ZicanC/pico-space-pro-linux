#!/bin/bash
# 容器里：本测试内核比 stageA 多开的驱动，如果改成模块，在原厂 GKI 上能不能加载？
# 办法：取这些驱动的目标文件（内建编译的产物），算出它们作为一个模块时要从内核导入的符号，
# 逐个到 A1 的 Module.symvers（按原厂 KMI 导出表编出来的符号 + CRC）里查。原厂 CONFIG_TRIM_UNUSED_KSYMS=y，
# 不在表里的符号就是原厂内核没有导出的。
#   /build = 构建卷   /symvers = WORK/kernel/out/psl/Module.symvers（只读）
set -euo pipefail
cd /build/linux-6.12.58
awk '$4=="EXPORT_SYMBOL" || $4=="EXPORT_SYMBOL_GPL" || $4=="EXPORT_SYMBOL_NS" || $4=="EXPORT_SYMBOL_NS_GPL" || NF>=4 {print $2}' /symvers | sort -u > /tmp/exported
check() {  # check <名字> <目标文件…>
  local name=$1; shift
  nm -u "$@" 2>/dev/null | awk '$1=="U"{print $2}' | sort -u > /tmp/undef
  nm --defined-only "$@" 2>/dev/null | awk 'NF==3{print $3}' | sort -u > /tmp/def
  comm -23 /tmp/undef /tmp/def | grep -vE '^(__stack_chk_|_mcount|__aarch64_|__kcfi_|__sanitizer_|__ubsan_)' > /tmp/need || true
  comm -23 /tmp/need /tmp/exported > /tmp/missing || true
  printf '%-28s 需要导入 %3d 个符号，原厂导出表里没有的 %d 个%s\n' "$name" "$(wc -l < /tmp/need)" "$(wc -l < /tmp/missing)" \
    "$([ -s /tmp/missing ] && echo "：$(tr '\n' ' ' < /tmp/missing)")"
}
objs() { find "$1" -maxdepth 1 -name '*.o' ! -name 'built-in.o' ! -name '*.mod.o'; }
mapfile -t o < <(objs drivers/gpu/drm/virtio)
check "DRM_VIRTIO_GPU (virtio-gpu)" "${o[@]}"
check "VIRTIO_INPUT"               drivers/virtio/virtio_input.o
check "VIRTIO_DMA_SHARED_BUFFER"   drivers/virtio/virtio_dma_buf.o
check "NET_9P_VIRTIO"              net/9p/trans_virtio.o
mapfile -t o < <(objs fs/9p)
check "9P_FS"                      "${o[@]}"
check "USB_DUMMY_HCD"              drivers/usb/gadget/udc/dummy_hcd.o
