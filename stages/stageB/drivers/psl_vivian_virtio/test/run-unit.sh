#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# run-unit.sh - userspace unit test of the psl_vivian_virtio resource-table
# parser (psl_vv_rsc.h): test/rsc_test.c built with gcc and clang, ASan +
# UBSan (no recovery; clang: UBSan in trap mode), -Wall -Wextra
# -Werror, inside psl-stageb-base.
# Log: logs/p1-drv-virtio-unit.log (UNIT_LOG overrides). Exit 0 = PASS.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=../../../env.sh
source "$S/env.sh"
LOG="${UNIT_LOG:-$LOG_DIR/p1-drv-virtio-unit.log}"
C_DIR=/stageb/drivers/psl_vivian_virtio/test

{
  echo "# run-unit.sh $(date -u +%FT%TZ) psl_vv_rsc.h sha256 $(shasum -a 256 "$HERE/../psl_vv_rsc.h" | cut -c1-16)"
  drun --name "psl-stageb-drvvirtio-unit-$$" -- bash -c "
    set -euo pipefail
    # gcc: ASan + UBSan runtime; clang-19 (no compiler-rt in the image): UBSan in trap mode
    echo \"== gcc: \$(gcc --version | head -n1) (-fsanitize=address,undefined)\"
    gcc -std=gnu11 -O1 -g -Wall -Wextra -Werror -fsanitize=address,undefined \
      -fno-sanitize-recover=all -o /tmp/rsc_test-gcc $C_DIR/rsc_test.c
    ASAN_OPTIONS=detect_leaks=1 /tmp/rsc_test-gcc
    echo \"== clang-19: \$(clang-19 --version | head -n1) (-fsanitize=undefined, trap)\"
    clang-19 -std=gnu11 -O2 -g -Wall -Wextra -Werror -fsanitize=undefined \
      -fsanitize-trap=all -o /tmp/rsc_test-clang $C_DIR/rsc_test.c
    /tmp/rsc_test-clang
  "
} 2>&1 | tee "$LOG"
rc=${PIPESTATUS[0]}
if [ "$rc" = 0 ] && [ "$(grep -c '^RSC-TEST: PASS' "$LOG")" = 2 ]; then
  echo "UNIT: PASS" | tee -a "$LOG"
else
  echo "UNIT: FAIL (rc $rc)" | tee -a "$LOG"
  exit 1
fi
