#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# run-all.sh - builds and runs the whole psl_litequeue unit-test matrix (sequentially) and
# writes logs/p1-drv-lq-summary.log. Takes ~15 min wall (the debug kernel dominates).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../../env.sh
source "$HERE/../../../env.sh"
SUM="$LOG_DIR/p1-drv-lq-summary.log"
bash "$HERE/build-test.sh" all > "$LOG_DIR/p1-drv-lq-build-test.log" 2>&1 || die "build-test failed"
MATRIX=(
  "base basic" "base basic-strict" "base noap-none" "base noap-badtype" "base noap-badid"
  "base noap-short" "base noap-fail" "base noap-sendfail" "base noap-stub" "base noap-nocma"
  "stock basic" "stock basic-strict" "stock noap-none" "stock noap-fail" "stock noap-sendfail"
  "stock noap-stub" "stock noap-nocma"
  "debug basic-strict" "debug basic"
)
{
  echo "# psl_litequeue unit tests $(date -u +%FT%TZ)"
  echo "# sources: $(cd "$STAGEB_DIR" && shasum -a 256 drivers/psl_litequeue/psl_litequeue.c drivers/psl_litequeue/psl_vivian_testctl.c drivers/psl_litequeue/test/lq_test.c drivers/psl_litequeue/test/mock_liteipc/psl_liteipc.c | awk '{printf "%s=%s ", $2, substr($1,1,16)}')"
} > "$SUM"
fail=0
for m in "${MATRIX[@]}"; do
  set -- $m
  rc=0
  bash "$HERE/run-test.sh" --variant "$1" "$2" > /dev/null 2>&1 || rc=$?
  log="$LOG_DIR/p1-drv-lq-$1-$2.log"
  line="$1 $2 rc=$rc $(grep -a -E '^LQ-TEST' "$log" | head -1) | $(grep -a -E '^lqtest: kernel-log problems' "$log" | head -1) | $(grep -a -E '^\[bringup\] (wall|exit|verdict)' "$log" | tr '\n' ' ')"
  echo "$line" | tee -a "$SUM"
  [ "$rc" = 0 ] || fail=1
done
# determinism: same case twice under icount
bash "$HERE/run-test.sh" --suffix -b basic > /dev/null 2>&1 || fail=1
if diff <(grep -av -e '^# ' -e '^\[bringup\]' "$LOG_DIR/p1-drv-lq-base-basic.log") \
        <(grep -av -e '^# ' -e '^\[bringup\]' "$LOG_DIR/p1-drv-lq-base-basic-b.log") > /dev/null; then
  echo "determinism: base basic twice -> serial logs identical" | tee -a "$SUM"
else
  echo "determinism: base basic twice -> serial logs DIFFER" | tee -a "$SUM"
fi
echo "LQ-MATRIX: $([ "$fail" = 0 ] && echo PASS || echo FAIL) ${#MATRIX[@]} runs" | tee -a "$SUM"
rm -f "$OUT_DIR"/p1-drv-lq/run/*/initramfs.cpio.gz
exit "$fail"
