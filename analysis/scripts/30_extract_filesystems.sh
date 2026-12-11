#!/usr/bin/env bash
# Usage: 30_extract_filesystems.sh <version>
# Extract every EROFS / ext4 partition image into $PSL_WORK/<version>/fs/<partition>/.
# Read-only on the images. Note: macOS filesystems are case-insensitive by default;
# files that differ only by case will collide (logged to fs/_extract.log).
source "$(dirname "$0")/common.sh"
psl_version_dirs "$1"
DEBUGFS="$(brew --prefix e2fsprogs)/sbin/debugfs"
log="$FS_DIR/_extract.log"; : > "$log"

magic_at() { dd if="$1" bs=1 skip="$2" count="$3" 2>/dev/null | xxd -p; }

for img in "$IMG_DIR"/*.img; do
  part="$(basename "$img" .img)"
  out="$FS_DIR/$part"
  if [ "$(magic_at "$img" 1024 4)" = "e2e1f5e0" ]; then
    echo "[erofs] $part"; rm -rf "$out"; mkdir -p "$out"
    fsck.erofs --extract="$out" --no-preserve "$img" >>"$log" 2>&1 || echo "  ! errors, see $log"
  elif [ "$(magic_at "$img" 1080 2)" = "53ef" ]; then
    echo "[ext4]  $part"; rm -rf "$out"; mkdir -p "$out"
    "$DEBUGFS" -R "rdump / \"$out\"" "$img" >>"$log" 2>&1 || echo "  ! errors, see $log"
  fi
done
du -sh "$FS_DIR"/* 2>/dev/null
