#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# build.sh - build the P1-P3 guest userspace for aarch64 Linux (inside psl-stageb-base:1)
# and assemble the payload directories.
#
#   userspace/build.sh [--patches 0|1] [--no-selftest]
#
# Outputs (out/userspace/, regenerated on every run):
#   build/pico-copro-p0/   unmodified pico-copro (baseline), make + static test_host run
#   build/pico-copro-p1/   pico-copro + userspace/pico-copro-patches/*.patch, same
#   bin/   copro-cli, test_host (static), driver-native-static (static), driver-native-dl,
#          copro-driver (unchanged difftest/driver.c, dlopen), abi-tests (static), strace
#   lib/   ld-linux-aarch64.so.1, libc.so.6, libdl.so.2, libpthread.so.0 (Debian trixie glibc
#          of psl-stageb-base:1), libpicocopro.so
#   payload/{abi,scenario,cli}/   ready for initramfs/build-initramfs.sh -p (run.sh, common.sh,
#          bin/, lib/, ref/)
#   BUILDINFO.txt   tool versions, PICO_PATCHES, sha256 of every output
# B8 (docs/b8-userspace.md): bin/sensor-abi (+ sensor-smoke when its source exists), bin/copro-cli-b8
#   (always the fully patched pico-copro build), payload/b8/ (base of the sensor-abi, cli-imu and
#   cli-timesync run names; definitions in drivers/test/p3/payloads/)
# --patches selects which pico-copro build goes into bin/, lib/ and the payloads
# (default: PICO_PATCHES from the environment, else 0 = baseline). Both builds are always made
# and both test_host runs must pass.
# Self-test (default on): the binaries are run inside the container without any device:
# every wait/timeout path must report its failure (short waits).
# Log: logs/p1-userspace-build.log unless UT_LOG is set.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../env.sh
source "$HERE/../env.sh"

PATCHES=${PICO_PATCHES:-0}
SELFTEST=1
while [ $# -gt 0 ]; do
  case "$1" in
    --patches) PATCHES=$2; shift 2 ;;
    --no-selftest) SELFTEST=0; shift ;;
    --tsync-tests) exec bash "$HERE/tsync-tests/build.sh" ;;   # B8: only out/b8/tsync/bin/tsync-abi
    -h|--help) sed -n '3,31p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown option $1" ;;
  esac
done
case "$PATCHES" in 0|1) ;; *) die "--patches must be 0 or 1" ;; esac
LOGF=${UT_LOG:-$LOG_DIR/p1-userspace-build.log}

ensure_base_image
log "building userspace (PICO_PATCHES=$PATCHES, selftest=$SELFTEST) -> out/userspace, log $LOGF"
set +e
drun -e PICO_PATCHES="$PATCHES" -e UT_SELFTEST="$SELFTEST" -e SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-1700000000}" \
  -- bash /stageb/userspace/tools/build-in-container.sh > "$LOGF" 2>&1
rc=$?
set -e
tail -n 25 "$LOGF"
[ "$rc" = 0 ] || die "userspace build failed (rc $rc), see $LOGF"
log "userspace build OK"
