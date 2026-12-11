#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# run-host-tests.sh - stage B7 host tests of the shared container parser
# (drivers/psl_vivian_boot/psl_part_info.c) and of the synthetic image generator
# (userspace/boot-tools/mk-part-info.py). No QEMU, no kernel, no vendor file.
#
#   drivers/psl_vivian_boot/test/run-host-tests.sh [FUZZ_ITERATIONS]
#
# In the stage B tool container: builds psl-part-info and fuzz-part-info with gcc (-Wall -Wextra
# -Werror -fsanitize=address,undefined, no recovery) and with clang (same warnings; the image has
# no compiler-rt, so no sanitizers there), then for each compiler runs test-part-info.py and the
# fuzzer (default 300000 iterations, two seeds).
# Log: logs/b7-host-unit.log (B7_HOST_LOG overrides). Exit 0 = everything passed.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=../../../env.sh
source "$S/env.sh"
ITER=${1:-300000}
LOG=${B7_HOST_LOG:-$LOG_DIR/b7-host-unit.log}
read -r -d '' SCRIPT <<'EOS' || true
set -euo pipefail
D=/stageb/drivers/psl_vivian_boot
U=/stageb/userspace/boot-tools
B=$(mktemp -d /tmp/b7-host.XXXXXX)
echo "# b7 host tests $(date -u +%FT%TZ)"
sha256sum $D/psl_part_info.c $D/psl_part_info.h $U/psl-part-info.c $U/mk-part-info.py \
          $D/test/fuzz-part-info.c $D/test/test-part-info.py | sed 's#/stageb/##'
rc=0
for cc in gcc clang-19; do
  F="-std=gnu11 -O1 -g -Wall -Wextra -Werror -I$D"
  # the tool image has no compiler-rt for clang: sanitizers with gcc only
  SAN="-fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-omit-frame-pointer"
  [ $cc = gcc ] || SAN=""
  F="$F $SAN"
  mkdir -p $B/$cc
  $cc $F $U/psl-part-info.c $D/psl_part_info.c -o $B/$cc/psl-part-info
  $cc $F $D/test/fuzz-part-info.c $D/psl_part_info.c -o $B/$cc/fuzz-part-info
  echo "== $cc $($cc -dumpversion): built with -Wall -Wextra -Werror ${SAN:-(no sanitizers)}"
  export ASAN_OPTIONS=detect_leaks=1:abort_on_error=0 UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1
  python3 $D/test/test-part-info.py $B/$cc/psl-part-info $U/mk-part-info.py $B/$cc/work || rc=1
  $B/$cc/fuzz-part-info "$ITER" || rc=1
  $B/$cc/fuzz-part-info "$ITER" 0x1234567 || rc=1
done
rm -rf "$B"
echo "b7-host-unit: $([ $rc = 0 ] && echo PASS || echo FAIL)"
exit $rc
EOS
set +e
drun -e ITER="$ITER" -- bash -c "$SCRIPT" 2>&1 | tee "$LOG"
rc=${PIPESTATUS[0]}
exit "$rc"
