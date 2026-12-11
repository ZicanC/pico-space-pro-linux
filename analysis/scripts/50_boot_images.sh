#!/usr/bin/env bash
# Usage: 50_boot_images.sh <version>
# Unpack boot-type images with AOSP unpack_bootimg, find kernel version strings,
# and write reports/<version>/boot.md.
source "$(dirname "$0")/common.sh"
psl_version_dirs "$1"
UNPACK="$PSL_TOOLS/mkbootimg/unpack_bootimg.py"
rep="$REPORT_DIR/boot.md"

kernel_version() {  # print "Linux version ..." from a raw or compressed kernel
  local k="$1" s
  s="$(LC_ALL=C strings -n 12 "$k" | grep -m1 'Linux version' || true)"
  if [ -z "$s" ]; then
    for dec in "gzip -dc" "lz4 -dc" "xz -dc" "zstd -dc"; do
      s="$($dec "$k" 2>/dev/null | LC_ALL=C strings -n 12 | grep -m1 'Linux version' || true)"
      [ -n "$s" ] && break
    done
  fi
  echo "${s:-（未找到）}"
}

{
  echo "# 启动镜像"
  echo
  echo "由 \`analysis/scripts/50_boot_images.sh\` 生成（AOSP \`unpack_bootimg\`）。"
  for part in boot init_boot vendor_boot recovery; do
    img="$IMG_DIR/$part.img"; [ -f "$img" ] || continue
    out="$BOOT_DIR/$part"; rm -rf "$out"; mkdir -p "$out"
    echo; echo "## \`$part\`"; echo
    echo '```'
    python3 "$UNPACK" --boot_img "$img" --out "$out" 2>&1 | grep -vE '^\s*$' | head -40
    echo '```'
    if [ -s "$out/kernel" ]; then
      echo; echo "- 内核：\`$(kernel_version "$out/kernel")\`"
      echo "- 内核格式：$(file -b "$out/kernel" | cut -c1-80)"
    fi
    for rd in "$out"/ramdisk "$out"/vendor_ramdisk*; do
      [ -s "$rd" ] && echo "- ramdisk \`$(basename "$rd")\`：$(file -b "$rd" | cut -c1-60)，$(du -h "$rd" | cut -f1)"
    done
    [ -s "$out/dtb" ] && echo "- dtb：$(du -h "$out/dtb" | cut -f1)"
  done
  echo; echo "## \`kernel\` 分区"; echo
  echo "这不是 Android 启动镜像，而是 Vivian 协处理器的系统，见 [vivian.md](vivian.md)。"
} > "$rep"

# Unpack ramdisks (cpio, possibly compressed) so their files can be inventoried.
for rd in "$BOOT_DIR"/*/ramdisk "$BOOT_DIR"/*/vendor_ramdisk*; do
  [ -s "$rd" ] || continue
  d="$rd.d"; rm -rf "$d"; mkdir -p "$d"
  ( cd "$d" && { lz4 -dc "$rd" 2>/dev/null || gzip -dc "$rd" 2>/dev/null || cat "$rd"; } | cpio -idm --quiet 2>/dev/null || true )
done
cat "$rep"
