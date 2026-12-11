#!/usr/bin/env bash
# 用解开的原厂 system / system_ext 目录重建带 SELinux 标签的精简 erofs，供 QEMU 测试用。
# （镜像目录里只有 vendor.img、odm.img 的原始镜像；system 等只有解开的目录，解包时丢了标签和属主。）
# 标签按原厂各分区的 file_contexts 重新打；属主统一成 root。去掉了 APK、Java 框架、字体、
# 算法数据等与本测试无关的大目录，所以不是原厂镜像的等价物。product 分区不打包（本测试用不到）。
# 产物在 out/stock-images/（含原厂文件：不分发、不进仓库）。已存在且输入没变就跳过。
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../env.sh
source "$HERE/../env.sh"
DEST=$OUT_DIR/stock-images
mkdir -p "$DEST"
stamp="$PSL_FW_VERSION $(shasum -a 256 "$0" | cut -c1-16)"
if [ -f "$DEST/.stamp" ] && [ "$(cat "$DEST/.stamp")" = "$stamp" ] && [ -f "$DEST/android-root.erofs" ]; then
  log "stock-images 已是最新"; exit 0
fi
[ -d "$PSL_FS_DIR/system/system/bin" ] || die "找不到原厂文件树: $PSL_FS_DIR"
log "重建带标签的 erofs（几分钟）"
toolsrun -v "$PSL_FS_DIR:/stock/fs:ro" -- bash -euc '
D=/hybris/out/stock-images
F=/stock/fs
cat $F/system/system/etc/selinux/plat_file_contexts $F/system_ext/etc/selinux/system_ext_file_contexts \
    $F/product/etc/selinux/product_file_contexts $F/vendor/etc/selinux/vendor_file_contexts \
    $F/odm/etc/selinux/odm_file_contexts 2>/dev/null > /tmp/file_contexts
mk() { # 名字 源目录 挂载点 排除正则…
  name=$1; src=$2; mp=$3; shift 3
  args=()
  for x in "$@"; do args+=(--exclude-regex="$x"); done
  mkfs.erofs -zlz4hc -T"$SOURCE_DATE_EPOCH" -U00000000-0000-0000-0000-0000000000a3 --all-root \
     --file-contexts=/tmp/file_contexts --mount-point="$mp" "${args[@]}" "$D/$name.tmp" "$src" >/tmp/mkfs-$name.log 2>&1 \
     || { tail -5 /tmp/mkfs-$name.log; exit 1; }
  mv "$D/$name.tmp" "$D/$name"
  ls -l "$D/$name" | awk "{print \$5, \$9}"
}
mk android-root.erofs $F/system / \
   "^system/(app|priv-app|framework|fonts|media)$" "^system/etc/(pxr|pxrconfig|pcit|webapp_base_template)$" \
   "^system/bin/machine_data_collection$" "^system/apex/com\.android\.virt\.apex$"
mk system_ext.erofs $F/system_ext /system_ext \
   "^(app|priv-app|framework)$" "^etc/AlgSwift$" \
   "^apex/(com\.pico.*|com\.spatial.*|com\.android\.compos.*|com\.android\.vndk\.v3[123]\.apex)$"
'
echo "$stamp" > "$DEST/.stamp"
log "stock-images 完成: $(du -sh "$DEST" | cut -f1)"
