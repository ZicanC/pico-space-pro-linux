#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# build.sh - build stock/hdma-test/psl_copro_hdma_test for the unmodified stock GKI kernel
# through the ACK route (stock/modbuild/build-ext-module.sh, docs/p0-module-build.md).
#   out/b6/hdma-test/psl_copro_hdma_test/psl_copro_hdma_test.ko (+ build.log, check.txt)
#   log: logs/b6-hdma-test-build.log
# The import CRCs of the copro_hdma_* symbols come from the stock ABI dump
# (out/modbuild/stock-module-exports.tsv), as for psl_copro_testctl.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../env.sh
source "$HERE/../../env.sh"
O=$OUT_DIR/b6/hdma-test
tsv=$OUT_DIR/modbuild/stock-module-exports.tsv
[ -f "$tsv" ] || die "missing $tsv (stock ABI dump of the modbuild task)"
mkdir -p "$O"
awk -F'\t' 'BEGIN{OFS="\t"} $5=="copro_hdma" {
    print $2, $1, "copro_hdma", ($3=="1" ? "EXPORT_SYMBOL_GPL" : "EXPORT_SYMBOL"), $4 }' "$tsv" \
  > "$O/copro_hdma.symvers"
[ -s "$O/copro_hdma.symvers" ] || die "no copro_hdma exports in $tsv"
{
  echo "# stock/hdma-test/build.sh $(date -u +%FT%TZ)"
  "$STAGEB_DIR/stock/modbuild/build-ext-module.sh" --extra-symbols "$O/copro_hdma.symvers" \
    "$HERE/psl_copro_hdma_test" "$O/psl_copro_hdma_test"
  echo "sha256 $(shasum -a 256 "$O/psl_copro_hdma_test/psl_copro_hdma_test.ko" | cut -c1-64)  out/b6/hdma-test/psl_copro_hdma_test/psl_copro_hdma_test.ko"
  echo "HDMA-TEST-BUILD: OK"
} 2>&1 | tee "$LOG_DIR/b6-hdma-test-build.log"
