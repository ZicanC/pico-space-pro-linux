#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# b6-matrix.sh - stage B6 differential H12: compare the runs of scripts/b6-run.sh on
# configuration a (stock copro_hdma) with b and c (unmodified mainline dw-edma + glue
# psl_vivian_hdma) - the user-visible result lines byte for byte and the device-level transcript
# semantically (tnorm rule N20). run-all.sh step b6-compare calls it. docs/b6-integration.md.
#
#   difftest/b6-matrix.sh [--root DIR] [--out LOG]
#
#   --root DIR   run directories <DIR>/<cfg>/<name> (default out/b6/final)
#   --out LOG    matrix table (default logs/b6-final-matrix.log)
#
# Per run name and pair (a-b, a-c, b-c):
#   USER OUTPUT  stdout.txt (the RESULT / SUMMARY / CHECK lines) byte for byte.  For a run name
#                with an expectation file difftest/b6-expect/<name>.a-vs-mainline.diff the
#                a-b / a-c difference must be exactly that file (EXPECTED), i.e. the documented
#                real differences of the stock module and nothing else; b-c must be identical.
#                The informational run name "align" is not compared against a (its stock result
#                depends on the address kmalloc returns, finding F6): instead every mainline
#                case must be correct and a's page-aligned cases must be correct.
#   SEMANTIC     difftest/compare.sh (tdiff --semantic, N20): the transcript, plus the boot
#                checks and the exit codes.  STRICT is run as information only.
#                Required to be IDENTICAL for every pair of the run names xfer and conc, and for
#                b-c of every run name.  For a-b / a-c of the run names errors and align it is
#                information: there the stock module and mainline dw-edma really do behave
#                differently (an abort that the stock API reports as success, the lost
#                completion, the small-buffer mapping of finding F6), so the device-level
#                traffic differs as well; those differences are the result of the experiment and
#                are listed in docs/b6-integration.md section 4, not normalised away.
# Findings: the differences that remain after N20 are listed in docs/b6-integration.md section 4;
# this script checks that they are still exactly the documented ones.
# Exit: 0 everything as expected, 1 otherwise.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../env.sh
source "$HERE/../env.sh"
set +e
S=$STAGEB_DIR
ROOT=$OUT_DIR/b6/final
OUTLOG=$LOG_DIR/b6-final-matrix.log
while [ $# -gt 0 ]; do
  case "$1" in
    --root) ROOT=$2; shift 2 ;;
    --out) OUTLOG=$2; shift 2 ;;
    -h|--help) sed -n '3,/^set -uo/{/^set -uo/!p;}' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "b6-matrix.sh: unknown argument $1" >&2; exit 2 ;;
  esac
done
NAMES=(xfer conc errors align)
PAIRS=(a-b a-c b-c)
EXPECT=$HERE/b6-expect
W=$(mktemp -d "${TMPDIR:-/tmp}/psl-b6-matrix.XXXXXX")
trap 'rm -rf "$W"' EXIT
fail=0
nuo=0 nsem=0 ntot=0 nstrict=0

{
  echo "# B6 matrix (difftest/b6-matrix.sh) $(date -u +%FT%TZ)"
  echo "# runs $ROOT  compare.sh $(shasum -a 256 "$HERE/compare.sh" | cut -c1-16)  tnorm $(shasum -a 256 "$S/qemu/test/tnorm.py" | cut -c1-16)  tdiff-allow $(shasum -a 256 "$S/qemu/test/tdiff-allow.txt" | cut -c1-16) ($(grep -cvE '^[[:space:]]*(#|$)' "$S/qemu/test/tdiff-allow.txt") entries)"
  echo "# user output = stdout.txt (hdma-test RESULT / SUMMARY + b6-h12 CHECK lines), byte for byte"
  printf '%-8s %-5s %-12s %-34s %s\n' NAME PAIR "USER OUTPUT" "SEMANTIC (transcript)" STRICT
} > "$OUTLOG"

for n in "${NAMES[@]}"; do
  for p in "${PAIRS[@]}"; do
    x=${p%-*} y=${p#*-}
    A=$ROOT/$x/$n B=$ROOT/$y/$n
    if [ ! -f "$A/stdout.txt" ] || [ ! -f "$B/stdout.txt" ]; then
      printf '%-8s %-5s %s\n' "$n" "$p" "MISSING run dir" >> "$OUTLOG"; fail=1; continue
    fi
    ntot=$((ntot + 1))
    # ---- user output
    uo=""
    exp=$EXPECT/$n.a-vs-mainline.diff
    diff -u --label "a/$n" --label "b/$n" "$A/stdout.txt" "$B/stdout.txt" > "$W/d" 2>&1
    if [ ! -s "$W/d" ]; then
      uo=IDENTICAL; nuo=$((nuo + 1))
    elif [ "$n" = align ] && [ "$x" = a ]; then
      uo="INFO($(grep -c '^[-+]hdma-test' "$W/d") lines)"; nuo=$((nuo + 1))
    elif [ "$x" = a ] && [ -f "$exp" ]; then
      if diff -q <(sed '1,2d' "$W/d") <(sed '1,2d' "$exp") > /dev/null; then
        uo=EXPECTED; nuo=$((nuo + 1))
      else
        uo="UNEXPECTED"; fail=1
        { echo "--- $n $p: the user-output difference is not the documented one"
          echo "    (expected difftest/b6-expect/$n.a-vs-mainline.diff)"
          diff <(sed '1,2d' "$exp") <(sed '1,2d' "$W/d") | sed 's/^/    /'; } >> "$OUTLOG"
      fi
    else
      uo="DIFFERENT($(grep -c '^[-+]hdma-test' "$W/d") lines)"; fail=1
      { echo "--- $n $p: user output differs"; sed 's/^/    /' "$W/d" | head -40; } >> "$OUTLOG"
    fi
    # ---- semantic transcript (and the boot / exit-code checks of compare.sh)
    L=$LOG_DIR/b6-final-cmp-$p-$n
    bash "$HERE/compare.sh" --pair "$p" --name "$n" --out "$W/cmp" "$A" "$B" > "$L.log" 2>&1
    tr=$(grep -a '^transcript ' "$L.log" | tail -1 | sed 's/^transcript *//' | cut -c1-33)
    req=1
    case "$n:$x" in errors:a|align:a) req=0 ;; esac
    if [ "$req" = 0 ]; then
      nd=$(sed -n 's/^transcript *DIFFERENT (\([0-9]*\) difference.*/\1/p' "$L.log" | tail -1)
      case "$tr" in IDENTICAL*) nsem=$((nsem + 1)) ;;
                    *) tr="INFO (${nd:-?} differences, section 4)" ;; esac
      { echo "--- $n $p: device-level differences (information, docs/b6-integration.md section 4):"
        grep -a '^    --- stream ' "$L.log" | sed 's/^ *//; s/^/    /'; } >> "$OUTLOG"
    else
      case "$tr" in IDENTICAL*) nsem=$((nsem + 1)) ;; *) fail=1 ;; esac
    fi
    bash "$HERE/compare.sh" --strict --pair "$p" --name "$n" "$A" "$B" > "$L-strict.log" 2>&1
    sv=$(grep -a '^verdict:' "$L-strict.log" | tail -1 | sed 's/verdict: //')
    case "$sv" in PASS*) nstrict=$((nstrict + 1)) ;; esac
    printf '%-8s %-5s %-12s %-34s %s\n' "$n" "$p" "${uo:-?}" "${tr:-ERROR}" "${sv:-?}" >> "$OUTLOG"
    rm -rf "$W/cmp"
  done
done

# ---- the assertions that replace a byte comparison for the informational run name "align"
if [ -f "$ROOT/b/align/stdout.txt" ]; then
  for c in b c; do
    [ -f "$ROOT/$c/align/stdout.txt" ] || continue
    bad=$(grep -cE 'verify=fail|MISMATCH' "$ROOT/$c/align/stdout.txt")
    echo "align $c: $(grep -c '^hdma-test: RESULT' "$ROOT/$c/align/stdout.txt") results, $(grep -c 'vram .* match' "$ROOT/$c/align/stdout.txt") model checksums match, $bad wrong (must be 0: mainline dw-edma is correct for every probed buffer)" >> "$OUTLOG"
    [ "$bad" = 0 ] || fail=1
  done
  if [ -f "$ROOT/a/align/stdout.txt" ]; then
    abad=$(grep -E 'al-l4096|al-vmalloc' "$ROOT/a/align/stdout.txt" | grep -cE 'verify=fail|MISMATCH')
    atot=$(grep -cE 'MISMATCH|verify=fail' "$ROOT/a/align/stdout.txt")
    echo "align a (stock, informational): $atot wrong result(s) with small / unaligned kmalloc buffers (finding F6), $abad of the page-aligned cases wrong (must be 0)" >> "$OUTLOG"
    [ "$abad" = 0 ] || fail=1
  fi
fi

{
  echo "overall: $([ $fail = 0 ] && echo PASS || echo FAIL) (user output $nuo/$ntot as expected, semantic $nsem/$ntot IDENTICAL, strict $nstrict/$ntot PASS)"
  echo "findings (real differences stock vs mainline): docs/b6-integration.md section 4"
} >> "$OUTLOG"
cat "$OUTLOG"
exit "$fail"
