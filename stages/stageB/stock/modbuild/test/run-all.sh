#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
# Everything of the module-build P0 task, in order (each step is idempotent):
#   setup-ack.sh -> build-test.sh -> build-stubs.sh --natural-crc -> abi-check.sh -> kCFI scan ->
#   load tests: ab (cpu max, cortex-a53 = dynamic SCS, mte=on = KASAN_HW_TAGS), stubs (cpu max and cortex-a53),
#   negative-crc, negative-cfi (both expected to show the refusal / the CFI trap).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../../env.sh
source "$HERE/../../../env.sh"
"$HERE/../setup-ack.sh"
"$HERE/build-test.sh" > /dev/null
"$HERE/../../stubs/build-stubs.sh" --natural-crc > /dev/null
"$HERE/../abi-check.sh" > /dev/null
# kCFI ids of our modules vs the ids in front of stock module functions of the same type
drun -- python3 -I /stageb/stock/modbuild/tools/kcfi_stock_scan.py \
  --expect /stageb/stock/modbuild/test/mod_a/kcfi-expect.txt --expect /stageb/stock/modbuild/test/mod_b/kcfi-expect.txt \
  --expect /stageb/stock/stubs/psl_msm_pcie_stub/kcfi-expect.txt \
  --ours /stageb/out/modbuild/test/mod_a/psl_test_a.ko --ours /stageb/out/modbuild/test/mod_b/psl_test_b.ko \
  --ours /stageb/out/modbuild/stubs/psl_msm_pcie_stub/psl_msm_pcie_stub.ko \
  /fwfs/vendor_dlkm/lib/modules /fwfs/system_dlkm/lib/modules > "$LOG_DIR/p0-modbuild-kcfi-stock-scan.log"
"$HERE/run-load-test.sh" ab
CPU=cortex-a53 LOG=$LOG_DIR/p0-modbuild-load-ab-cortex-a53.log "$HERE/run-load-test.sh" ab
MACHINE=virt,gic-version=3,mte=on LOG=$LOG_DIR/p0-modbuild-load-ab-mte.log "$HERE/run-load-test.sh" ab
LOG=$LOG_DIR/p0-modbuild-stubs-load.log "$HERE/run-load-test.sh" stubs
CPU=cortex-a53 LOG=$LOG_DIR/p0-modbuild-stubs-load-cortex-a53.log "$HERE/run-load-test.sh" stubs
"$HERE/run-load-test.sh" negative-crc
"$HERE/run-load-test.sh" negative-cfi || true   # ends in the expected CFI panic
echo "== summary"
for l in load-ab load-ab-cortex-a53 load-ab-mte stubs-load stubs-load-cortex-a53 load-negative-crc load-negative-cfi; do
  f=$LOG_DIR/p0-modbuild-$l.log
  printf '%-28s load-ok=%-3s load-fail=%-3s user=%-5s cfi-failure=%-3s disagrees=%-3s end=%s\n' "$l" \
    "$(grep -c '^PSL-LOAD: OK' "$f")" "$(grep -c '^PSL-LOAD: FAIL' "$f")" \
    "$(grep -o 'PSL-USER: PASS' "$f" | head -1 | cut -d' ' -f2 || true)" \
    "$(grep -c 'CFI failure' "$f")" "$(grep -c 'disagrees about version' "$f")" \
    "$(grep -q '^PSL-INIT: end' "$f" && echo yes || echo no)"
done | tee "$LOG_DIR/p0-modbuild-load-summary.log"
