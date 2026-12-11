#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
# Regenerate out/modbuild/api-availability.md from api-families.txt and the recovered stock ABI;
# symbols the stock kernel does not export are classified by a grep of the ACK source
# (TRIM_UNUSED_KSYMS-trimmed export / inline or macro / not in this kernel).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -e /.dockerenv ]; then
  # shellcheck source=../../../env.sh
  source "$HERE/../../../env.sh"
  drun -v psl-stageb-ack:/ack -- /stageb/stock/modbuild/api/make-table.sh
  exit $?
fi
A=/stageb/out/modbuild
T=/stageb/stock/modbuild
python3 -I $T/tools/api_table.py --abi $A $T/api/api-families.txt > /tmp/t0.md
grep -o '`[A-Za-z_0-9]*` (not exported)' /tmp/t0.md | tr -d '`' | awk '{print $1}' | sort -u > /tmp/absent.txt
cd /ack/src
while read -r s; do
  e=$(grep -rlE "EXPORT_SYMBOL(_GPL|_NS|_NS_GPL)?\($s[,)]" --include=*.c kernel mm drivers lib fs arch/arm64 block net 2>/dev/null | head -1 || true)
  i=$(grep -rlE "static inline .*\b$s\(|define $s\b" include 2>/dev/null | head -1 || true)
  echo "$s export_in_src=${e:--} inline_or_macro=${i:--}"
done < /tmp/absent.txt > $A/api-absent-info.txt
python3 -I $T/tools/api_table.py --abi $A --absent-info $A/api-absent-info.txt $T/api/api-families.txt > $A/api-availability.md
tail -1 $A/api-availability.md
