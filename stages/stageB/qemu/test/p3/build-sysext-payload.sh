#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# build-sysext-payload.sh - P3 fix phase (key: fix, finding V13): payload scenario-vendor-sysext =
# out/p3/a/payload/scenario-vendor with the vendor bionic LiteRPC / LiteQueue libraries replaced by
# the second build the firmware carries, system_ext/lib64/{literpc,lite_queue}.so (same NEEDED
# lists and sizes, different bytes). They are placed at the same path /vendor/lib64 inside the
# bionic root, so the linker configuration and run-vendor-driver.sh stay unchanged. Stock files are
# copied only below out/ (never distributed); the bionic MANIFEST lines are updated.
# Manifest: out/p3/a/payload-scenario-vendor-sysext.sha256. Log: logs/p3-fix-build-sysext.log
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../../env.sh"
P=$OUT_DIR/p3/a/payload
SRC=$P/scenario-vendor
DST=$P/scenario-vendor-sysext
[ -f "$PSL_FS_DIR/system_ext/lib64/literpc.so" ] || die "no $PSL_FS_DIR/system_ext/lib64/literpc.so"
{
  echo "# build-sysext-payload.sh $(date -u +%FT%TZ)"
  rm -rf "$DST"
  cp -a "$SRC" "$DST"
  for l in literpc.so lite_queue.so; do
    cp "$PSL_FS_DIR/system_ext/lib64/$l" "$DST/bionic/vendor/lib64/$l"
    sz=$(wc -c < "$DST/bionic/vendor/lib64/$l" | tr -d ' ')
    sh=$(shasum -a 256 "$DST/bionic/vendor/lib64/$l" | cut -c1-16)
    sed -i '' -E "s#^(/vendor/lib64/$l) [0-9]+ [0-9a-f]{16} .*#\\1 $sz $sh system_ext:lib64/$l (P3 fix V13: system_ext build at the vendor path)#" "$DST/bionic/MANIFEST.txt"
    echo "$l: vendor $(shasum -a 256 "$SRC/bionic/vendor/lib64/$l" | cut -c1-16) -> system_ext $sh"
  done
  grep -E 'literpc.so|lite_queue.so' "$DST/bionic/MANIFEST.txt"
  (cd "$DST" && find . -type f | LC_ALL=C sort | xargs shasum -a 256) > "$OUT_DIR/p3/a/payload-scenario-vendor-sysext.sha256"
  echo "# manifest $(wc -l < "$OUT_DIR/p3/a/payload-scenario-vendor-sysext.sha256" | tr -d ' ') files"
} 2>&1 | tee "$LOG_DIR/p3-fix-build-sysext.log"
