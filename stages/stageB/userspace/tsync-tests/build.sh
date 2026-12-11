#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# build.sh - build the B8 time sync ABI test (static aarch64, inside psl-stageb-base:1, the
# container of userspace/build.sh; also reachable as userspace/build.sh --tsync-tests).
#   out/b8/tsync/bin/tsync-abi     (nothing below out/userspace is touched)
#   logs/b8-ts-userspace-build.log (UT_LOG=path overrides)
# The compiler flags are those of abi-tests in userspace/tools/build-in-container.sh.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../env.sh
source "$HERE/../../env.sh"
LOGF=${UT_LOG:-$LOG_DIR/b8-ts-userspace-build.log}
mkdir -p "$OUT_DIR/b8/tsync/bin"
ensure_base_image
set +e
drun -e SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-1700000000}" -- bash -c '
  set -euo pipefail
  gcc --version | sed -n 1p
  o=/stageb/out/b8/tsync/bin/tsync-abi
  gcc -static -O2 -g -std=gnu11 -Wall -Wextra -Werror -o "$o.tmp" /stageb/userspace/tsync-tests/tsync-abi.c
  mv "$o.tmp" "$o"
  file "$o" | sed "s#/stageb/##"
  # without the device: must bail out, not crash
  set +e; "$o" --phase common > /tmp/nodev.txt 2>&1; rc=$?; set -e
  cat /tmp/nodev.txt
  [ "$rc" = 2 ] || { echo "self-test: expected exit 2 without the device, got $rc"; exit 1; }
  "$o" --bogus > /dev/null 2>&1 && { echo "self-test: --bogus accepted"; exit 1; }
  echo "sha256 $(sha256sum "$o" | cut -c1-64)  out/b8/tsync/bin/tsync-abi"
  echo "TSYNC-TESTS-BUILD: OK"
' > "$LOGF" 2>&1
rc=$?
set -e
tail -n 12 "$LOGF"
[ "$rc" = 0 ] || die "tsync-tests build failed (rc $rc), see $LOGF"
