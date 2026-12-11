# Shared settings for analysis scripts. Source this file; do not run it.
#
# Layout (everything except the repo lives OUTSIDE git):
#   $PSL_WORK/<version>/images/   partition images from payload.bin
#   $PSL_FS_ROOT/<version>/fs/    files extracted from filesystem images. On macOS this is a
#                                 case-sensitive APFS sparse image ($PSL_WORK/casefs.sparseimage,
#                                 mounted at /Volumes/psl-casefs), because Android trees contain
#                                 names that differ only by case.
#   $PSL_WORK/<version>/boot/     unpacked boot images
#   $PSL_WORK/<version>/dt/       device tree blobs and decompiled sources
#   $PSL_WORK/tools/              third-party tools (AOSP mkbootimg, avb)
#   <repo>/analysis/reports/<version>/   generated reports (committed)

set -euo pipefail
PSL_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PSL_WORK="${PSL_WORK:-$(cd "$PSL_REPO/.." && pwd)/work}"
PSL_TOOLS="$PSL_WORK/tools"

psl_fs_root() {
  if [ "$(uname)" = "Darwin" ]; then
    local img="$PSL_WORK/casefs.sparseimage" mnt="/Volumes/psl-casefs"
    if [ ! -d "$mnt" ]; then
      [ -f "$img" ] || hdiutil create -quiet -size 200g -type SPARSE -fs "Case-sensitive APFS" \
        -volname psl-casefs "${img%.sparseimage}" >&2
      hdiutil attach -quiet -nobrowse "$img" >&2
    fi
    echo "$mnt"
  else
    echo "$PSL_WORK"
  fi
}

psl_version_dirs() {
  local ver="$1"
  VER_DIR="$PSL_WORK/$ver"
  IMG_DIR="$VER_DIR/images"
  FS_DIR="$(psl_fs_root)/$ver/fs"
  BOOT_DIR="$VER_DIR/boot"
  DT_DIR="$VER_DIR/dt"
  REPORT_DIR="$PSL_REPO/analysis/reports/$ver"
  mkdir -p "$FS_DIR" "$BOOT_DIR" "$DT_DIR" "$REPORT_DIR"
}
