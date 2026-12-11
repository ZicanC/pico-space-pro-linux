#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# build.sh - static aarch64 build of sns-hold.c (inside psl-stageb-base:1) for the B8 run name
# "sensor-cycle": out/b8/sensor-cycle/bin/sns-hold, log logs/b8-sensor-cycle-build.log.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../../../../env.sh
source "$HERE/../../../../../env.sh"
mkdir -p "$OUT_DIR/b8/sensor-cycle/bin"
ensure_base_image
drun -e SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-1700000000}" -- bash -c '
  set -euo pipefail
  o=/stageb/out/b8/sensor-cycle/bin/sns-hold
  gcc -static -O2 -std=gnu11 -Wall -Wextra -Werror -o "$o.tmp" /stageb/drivers/test/p3/payloads/sensor-cycle/sns-hold.c
  mv "$o.tmp" "$o"
  echo "sha256 $(sha256sum "$o" | cut -c1-64)  out/b8/sensor-cycle/bin/sns-hold"
' > "$LOG_DIR/b8-sensor-cycle-build.log" 2>&1 || die "sns-hold build failed, see $LOG_DIR/b8-sensor-cycle-build.log"
tail -n 1 "$LOG_DIR/b8-sensor-cycle-build.log"
