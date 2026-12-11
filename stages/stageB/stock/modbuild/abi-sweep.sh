#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# abi-sweep.sh - compile every kernel header of the stock-compat ACK tree on its own (with the
# exact flags of an external module build) and compare every named type with the stock BTF
# (tools/abi_sweep.py).  Broader than abi-check.sh: it also covers headers our modules do not
# include yet.  Accepted differences: compat/known-abi-differences.txt.
#
#   abi-sweep.sh [jobs]          (default 4; takes several minutes)
#
# Report: out/modbuild/abi-sweep.txt   Log: logs/p0-modbuild-abi-sweep.log
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
J=${1:-4}
if [ ! -e /.dockerenv ]; then
  # shellcheck source=../../env.sh
  source "$HERE/../../env.sh"
  drun --name "psl-stageb-abisweep-$$" -v psl-stageb-ack:/ack -- /stageb/stock/modbuild/abi-sweep.sh "$J" \
    2>&1 | tee "$LOG_DIR/p0-modbuild-abi-sweep.log"
  exit "${PIPESTATUS[0]}"
fi
B=/tmp/extmod/abi-probe
rm -rf "$B"; mkdir -p "$B"; cp -a /stageb/stock/modbuild/abi-probe/. "$B/"
make -s -C /ack/src O=/ack/out/stock ARCH=arm64 LLVM=-19 KCONFIG_EXT_PREFIX=/ack/compat/ M="$B" -j"$J" modules 2>&1 \
  | grep -v "Skipping BTF" || true
echo "# abi-sweep.sh $(date -u +%FT%TZ): flags from $B/.psl_abi_probe.o.cmd"
python3 -I /stageb/stock/modbuild/tools/abi_sweep.py --stock-btf /stageb/out/modbuild/stock-vmlinux.btf \
  --src /ack/src --objtree /ack/out/stock --cmd-file "$B/.psl_abi_probe.o.cmd" \
  --known /stageb/stock/modbuild/compat/known-abi-differences.txt \
  --report /stageb/out/modbuild/abi-sweep.txt --jobs "$J"
sed -n '1,/^== known differences/p' /stageb/out/modbuild/abi-sweep.txt | head -80
