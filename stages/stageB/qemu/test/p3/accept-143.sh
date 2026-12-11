#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# accept-143.sh - device-spec 14.3 acceptance self-test on the frozen config (a) reference
# (owner ref-a): the same kernel and scenario (scenario-static) at -smp 1 icount, -smp 2 icount
# and -smp 2 without icount must give 0 differences under tdiff --semantic. Also reported:
# --strict (global order + mode=) and --raw, which are NOT required to be identical across modes.
#   qemu/test/p3/accept-143.sh          (writes logs/p3-ref-a-accept-143.log)
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../../.." && pwd)"
T=$S/out/p3/a
LOG=$S/logs/p3-ref-a-accept-143.log
A=$T/scenario-static/scenario-static.transcript
B=$T/accept-smp2-icount/accept-smp2-icount.transcript
C=$T/accept-smp2-noicount/accept-smp2-noicount.transcript
C2=$T/accept-smp2-noicount/rerun/accept-smp2-noicount.transcript
rel() { echo "${1#"$S"/}"; }
fail=0
{
  echo "# device-spec 14.3 acceptance (P3 ref-a)  $(date -u +%FT%TZ)"
  for f in "$A" "$B" "$C" "$C2"; do
    echo "# $(rel "$f"): $(wc -l < "$f" | tr -d ' ') lines sha256 $(shasum -a 256 "$f" | cut -c1-16); $(sed -n 's/^# qemu: //p' "$(dirname "$f")/serial.log" | sed 's/ (volume.*sha256 / binary /')"
  done
  for pair in "A:B" "A:C" "B:C" "C:C2"; do
    x=${pair%:*}; y=${pair#*:}; fx=${!x}; fy=${!y}
    echo
    echo "################ semantic: $x=$(rel "$fx")  vs  $y=$(rel "$fy")"
    python3 "$S/qemu/test/tdiff.py" --semantic "$fx" "$fy"
    rc=$?
    echo "tdiff --semantic exit: $rc"
    [ "$rc" = 0 ] || fail=1
    for m in strict raw; do
      python3 "$S/qemu/test/tdiff.py" --$m --quiet "$fx" "$fy" > /dev/null 2>&1
      echo "info: tdiff --$m exit $? (not required across timing modes)"
    done
  done
  echo
  echo "ACCEPTANCE (14.3, --semantic, 4 pairs): $([ $fail = 0 ] && echo PASS || echo FAIL)"
} > "$LOG" 2>&1
tail -n 1 "$LOG"
exit $fail
