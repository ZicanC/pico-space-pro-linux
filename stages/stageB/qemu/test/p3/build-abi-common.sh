#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# build-abi-common.sh - assemble the P3 payload "abi-common" (owner p3-ab):
#   out/p3/a/payload/abi-common = frozen abi payload (out/p3/a/payload/abi: common.sh, abi-tests)
#   + bin/p3-simctl (the frozen copy in out/p3/a/payload/cli-ref/bin, built by ref-a's
#   build-p3-payload.sh) + run.sh = qemu/test/p3/payload-abi-common.sh.
# No compilation: every binary is a byte copy of the frozen snapshot. out/p3/a/payload.sha256
# (ref-a's manifest, referenced by the reference runs' model.txt) is left unchanged; the new
# directory is listed in out/p3/a/payload-abi-common.sha256. Log: logs/p3-ab-build-abi-common.log
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../../env.sh"
P=$OUT_DIR/p3/a/payload
[ -f "$P/abi/run.sh" ] && [ -x "$P/abi/bin/abi-tests" ] || die "missing $P/abi (frozen snapshot)"
[ -x "$P/cli-ref/bin/p3-simctl" ] || die "missing $P/cli-ref/bin/p3-simctl (build-p3-payload.sh)"
{
  echo "# build-abi-common.sh $(date -u +%FT%TZ)"
  rm -rf "$P/abi-common"
  cp -a "$P/abi" "$P/abi-common"
  cp "$P/cli-ref/bin/p3-simctl" "$P/abi-common/bin/p3-simctl"
  cp "$HERE/payload-abi-common.sh" "$P/abi-common/run.sh"
  chmod 755 "$P/abi-common/run.sh"
  echo "# source: abi/ (abi-tests $(shasum -a 256 "$P/abi/bin/abi-tests" | cut -c1-16)), cli-ref/bin/p3-simctl ($(shasum -a 256 "$P/cli-ref/bin/p3-simctl" | cut -c1-16)), qemu/test/p3/payload-abi-common.sh"
  (cd "$P" && find abi-common -type f | LC_ALL=C sort | xargs shasum -a 256 | sed 's#  #  ./#') | tee "$OUT_DIR/p3/a/payload-abi-common.sha256"
  echo "# ref-a manifest unchanged: $(shasum -a 256 "$OUT_DIR/p3/a/payload.sha256" | cut -c1-64)"
} 2>&1 | tee "$LOG_DIR/p3-ab-build-abi-common.log"
