#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# build-smoke.sh - build userspace/sensor-tests/sensor-smoke.c (static aarch64, inside
# psl-stageb-base:1, flags of abi-tests in userspace/tools/build-in-container.sh).
#   out/b8/sensor-smoke/bin/sensor-smoke     (nothing below out/userspace is touched)
#   logs/b8-sensor-smoke-build.log           (UT_LOG=path overrides)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../env.sh
source "$HERE/../../env.sh"
LOGF=${UT_LOG:-$LOG_DIR/b8-sensor-smoke-build.log}
mkdir -p "$OUT_DIR/b8/sensor-smoke/bin"
ensure_base_image
set +e
drun -e SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-1700000000}" -- bash -c '
  set -euo pipefail
  gcc --version | sed -n 1p
  o=/stageb/out/b8/sensor-smoke/bin/sensor-smoke
  gcc -static -O2 -g -std=gnu11 -Wall -Wextra -Werror -o "$o.tmp" /stageb/userspace/sensor-tests/sensor-smoke.c
  mv "$o.tmp" "$o"
  file "$o" | sed "s#/stageb/##"
  # without the devices: must report the missing prerequisites and exit 2
  set +e; "$o" --wait 1 > /tmp/nodev.txt 2>&1; rc=$?; set -e
  cat /tmp/nodev.txt
  [ "$rc" = 2 ] || { echo "self-test: expected exit 2 without the devices, got $rc"; exit 1; }
  echo "sha256 $(sha256sum "$o" | cut -c1-64)  out/b8/sensor-smoke/bin/sensor-smoke"
  echo "SENSOR-SMOKE-BUILD: OK"
' > "$LOGF" 2>&1
rc=$?
set -e
tail -n 8 "$LOGF"
[ "$rc" = 0 ] || die "sensor-smoke build failed (rc $rc), see $LOGF"
