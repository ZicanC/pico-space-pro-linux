#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
# Build the stub providers for the stock kernel into out/modbuild/stubs/<name>/ (exports with the
# CRCs the stock importers recorded: --stock-crc).  With --natural-crc additionally build
# psl_msm_pcie_stub WITHOUT the CRC override into out/modbuild/stubs-natural-crc/ (negative control
# for test/scenarios/negative-crc).  Log: logs/p0-modbuild-build-stubs.log
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../env.sh
source "$HERE/../../env.sh"
B=$HERE/../modbuild/build-ext-module.sh
{
  echo "# build-stubs.sh $(date -u +%FT%TZ)"
  for s in psl_ipc_logging_stub psl_msm_pcie_stub; do
    "$B" --stock-crc "$HERE/$s" "$OUT_DIR/modbuild/stubs/$s"
    grep -A12 '^# --stock-crc' "$OUT_DIR/modbuild/stubs/$s/build.log" | grep -E 'natural|crc_override'
  done
  if [ "${1:-}" = "--natural-crc" ]; then
    "$B" --no-check "$HERE/psl_msm_pcie_stub" "$OUT_DIR/modbuild/stubs-natural-crc/psl_msm_pcie_stub"
  fi
} 2>&1 | tee "$LOG_DIR/p0-modbuild-build-stubs.log"
