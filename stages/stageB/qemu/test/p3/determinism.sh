#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# determinism.sh - P3 ref-a: for every reference run dir out/p3/a/<name>/ compare rep 1 with
# rep 2 (rerun/): serial log body (without the '# ' header and the '[bringup]' trailer),
# transcript and every extracted payload file must be byte-identical (accept-smp2-noicount is
# reported but exempt: no icount). Writes out/p3/a/INDEX.txt and logs/p3-ref-a-determinism.log
# (DET_LOG overrides the log, DET_NAMES the run names; P3 fix phase).
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../../.." && pwd)"
A=$S/out/p3/a
body() { grep -av -e '^# ' -e '^\[bringup\]' "$1" | shasum -a 256 | cut -c1-16; }
fail=0
{
  echo "# P3 ref-a determinism / index  $(date -u +%FT%TZ)"
  echo "# $(grep -E '^(build_id|overlay_tree_sha256|qemu_binary_sha256)=' "$S/qemu/MODEL_VERSION" | tr '\n' ' ')"
  for d in ${DET_NAMES:-scenario-static scenario-dl scenario-vendor abi cli scenario-static-topo2 accept-smp2-icount accept-smp2-noicount}; do
    r=$A/$d; [ -d "$r" ] || { echo "== $d: MISSING"; fail=1; continue; }
    echo "== $d   ($(tr -d '\n' < "$r/qemu.txt" | sed 's/ (volume.*sha256 / binary /'))"
    echo "   $(grep -a '^init:' "$r/summary.txt")  $(grep -a '^bringup:' "$r/summary.txt")"
    same=1
    printf '   %-28s %-18s %-18s %s\n' file rep1 rep2 result
    for f in serial.log $(cd "$r" && ls | grep -v -e '^rerun$' -e '^extract.txt$' -e '^summary.txt$' -e '^run.args$' -e '^model.txt$' -e '^qemu.txt$' -e '^serial.log$' -e '^MODEL_VERSION$'); do
      if [ "$f" = serial.log ]; then h1=$(body "$r/$f"); h2=$(body "$r/rerun/$f"); else
        h1=$(shasum -a 256 "$r/$f" | cut -c1-16); h2=$(shasum -a 256 "$r/rerun/$f" 2>/dev/null | cut -c1-16); fi
      res=identical; [ "$h1" = "$h2" ] || { res=DIFFERENT; same=0; }
      printf '   %-28s %-18s %-18s %s\n' "$f" "$h1" "$h2" "$res"
    done
    if [ "$same" = 1 ]; then echo "   => rep1 == rep2: DETERMINISTIC"
    elif [ "$d" = accept-smp2-noicount ]; then echo "   => rep1 != rep2 (expected without icount; see logs/p3-ref-a-accept-143.log)"
    else echo "   => NOT DETERMINISTIC"; fail=1; fi
  done
  echo "overall (icount runs): $([ $fail = 0 ] && echo PASS || echo FAIL)"
} > "$A/INDEX.txt"
cp "$A/INDEX.txt" "${DET_LOG:-$S/logs/p3-ref-a-determinism.log}"
tail -n 1 "$A/INDEX.txt"
exit $fail
