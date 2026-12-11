#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# summary-b.sh - one line per configuration (b) run directory out/p3/b/*/ plus the a-b
# comparison verdicts (logs/p3-bringup-b-cmp-*.log), written to logs/p3-bringup-b-summary.log.
set -uo pipefail
S="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
main() {
  cd "$S" || return 1
  local L=logs/p3-bringup-b-summary.log d n f
  {
    echo "# p3-bringup-b summary $(date -u +%FT%TZ): configuration (b) = mainline 6.12.58-stageb + clean-room drivers"
    for d in out/p3/b/*/; do
      n=$(basename "$d"); [ -f "$d/summary.txt" ] || continue
      printf '%-26s' "$n"
      printf ' %s' "$(grep -a -m1 '\[bringup\] exit' "$d/serial.log" | sed 's/\[bringup\] //')"
      printf ' qemu %s' "$(grep -a -m1 '^# qemu' "$d/serial.log" | sed -n 's/.*binary sha256 \([0-9a-f]*\).*/\1/p')"
      printf ' | %s' "$(sed -n 's/^init: psl-init: done: //p' "$d/summary.txt")"
      [ -f "$d/driver.rc" ] && printf ' | driver %s, %s, strace.norm %s' "$(cat "$d/driver.rc")" \
        "$(cat "$d/diff-vs-copro-sim.txt" 2>/dev/null)" "$(shasum -a 256 "$d/strace.norm" | cut -c1-12)"
      grep -h '^abi:' "$d/summary.txt" | sed 's/^/ | /' | tr -d '\n'
      grep -h 'p3b: RESULT\|cli-pose:' "$d/summary.txt" | sed 's/^/ | /' | tr -d '\n'
      printf ' | %s' "$(grep -h 'kernel problem lines' "$d/summary.txt")"
      [ -f "$d/determinism.txt" ] && printf ' | rep2: %s' "$(tail -1 "$d/determinism.txt")"
      echo
    done
    echo "# a-b comparisons"
    for f in logs/p3-bringup-b-cmp-*.log; do
      [ -f "$f" ] || continue
      echo "$f: $(grep '^verdict' "$f")"
      sed -n '/--- summary/,/^verdict/p' "$f" | grep -E 'stdout|strace|transcript' | sed 's/^/   /'
    done
  } > "$L"
  cat "$L"
}
main "$@"; exit $?   # one line: parsed completely before main runs
