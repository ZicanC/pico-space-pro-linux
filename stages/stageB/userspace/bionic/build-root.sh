#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# build-root.sh - minimal bionic root that runs the VENDOR literpc.so / lite_queue.so of the
# stock firmware inside the stage B QEMU guest (no LD_PRELOAD simulator: real /dev and /sys).
#
#   userspace/bionic/build-root.sh [--no-selftest] [--log FILE]
#
# Inputs (read-only, build time only): stock runtime APEX ($PSL_APEX_DIR, default
# /Volumes/psl-casefs/<fw>/apex/com.android.runtime: linker64, bionic libc/libm/libdl,
# ld-android), stock partitions ($PSL_FS_DIR: vendor/lib64/{literpc,lite_queue}.so and every
# library in their DT_NEEDED closure, vendor copy first, then system), the difftest sources
# (userspace/pico-copro/difftest/{driver.c,crt_bionic.c}, difftest/native/driver-native.c)
# and userspace/bionic/{src,guest}.
# Outputs (contain stock files: never distribute, never copy outside out/):
#   out/bionic/build/              bionic-smoke, copro-driver-bionic, driver-native-bionic,
#                                  libpslprops.so (bionic), psl-logd (static glibc)
#   out/bionic/root/               the root; MANIFEST.txt lists every file with its origin
#   out/bionic/root.cpio           same tree as entries payload/bionic/... (newc, reproducible):
#                                  append it to an initramfs or unpack it at / of a payload tree
#   out/bionic/payload/            standalone test payload for initramfs -p (run.sh + bionic/)
#   out/bionic/payload-scenario/   out/userspace/payload/scenario + bionic/ (only if that exists):
#                                  the P3 scenario payload with psl.ut.variant=vendor usable
# The self-test (default on) runs the root with chroot inside the build container (privileged
# docker run, Docker VM kernel): smoke test and both drivers must start, load the vendor
# libraries and fail gracefully (no LiteRPC devices there).
# Log: logs/p1-bionic-build.log (or --log).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../env.sh
source "$HERE/../../env.sh"

SELFTEST=1
LOGF=$LOG_DIR/p1-bionic-build.log
while [ $# -gt 0 ]; do
  case "$1" in
    --no-selftest) SELFTEST=0; shift ;;
    --log) LOGF=$2; shift 2 ;;
    -h|--help) sed -n '3,32p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown option $1" ;;
  esac
done
: "${PSL_APEX_DIR:=/Volumes/psl-casefs/$PSL_FW_VERSION/apex/com.android.runtime}"
[ -f "$PSL_APEX_DIR/bin/linker64" ] || die "runtime APEX not found: $PSL_APEX_DIR (set PSL_APEX_DIR)"
[ -f "$PSL_FS_DIR/vendor/lib64/literpc.so" ] || die "vendor partition not found: $PSL_FS_DIR/vendor"

ensure_base_image
extra=(-v "$(dirname "$PSL_APEX_DIR"):/apex:ro" -e BIONIC_SELFTEST="$SELFTEST"
       -e SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-1700000000}")
# chroot + mounts of proc/sys/dev for the self-test need a privileged container
[ "$SELFTEST" = 1 ] && extra+=(--privileged)
[ "$(basename "$PSL_APEX_DIR")" = com.android.runtime ] || die "PSL_APEX_DIR must end in com.android.runtime"
log "building the bionic root -> out/bionic (self-test $SELFTEST), log $LOGF"
set +e
{
  echo "# p1-bionic: userspace/bionic/build-root.sh  $(date -u +%FT%TZ)"
  echo "# apex: $PSL_APEX_DIR  fs: $PSL_FS_DIR"
  drun "${extra[@]}" -- bash /stageb/userspace/bionic/tools/build-in-container.sh
} > "$LOGF" 2>&1
rc=$?
set -e
grep -E '^(OK|FAIL|root|root.cpio|bionic root build)' "$LOGF" >&2 || true
[ "$rc" = 0 ] || die "bionic root build failed (rc $rc), see $LOGF"
log "bionic root OK"
