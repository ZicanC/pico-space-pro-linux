#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# final-b.sh - final P3 configuration (b) runs: every NAME twice (rep 1 -> out/p3/b/<NAME>/,
# rep 2 -> out/p3/b/<NAME>/rerun/, as out/p3/a) with the deterministic recipe, then a determinism check per
# NAME (serial log without the '# ' header / '[bringup]' trailer, raw transcript, extracted
# results) written to out/p3/b/<NAME>/determinism.txt; summary logs/<prefix>-final.log
# (prefix: --log-prefix, default p3-bringup-b).
#
#   drivers/test/p3/final-b.sh [--check-only] [run-b.sh options] [NAME...]
#
# Default NAMEs: scenario-static scenario-dl scenario-vendor abi cli scenario-static-topo2
# (the configuration (a) reference run names). Options other than --check-only are passed to
# run-b.sh (e.g. --payload-root out/p3/a/payload, --qemu-volume V, --variant debug).
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../../.." && pwd)"
main() {
  local check_only=0 opts=() names=() variant=base n d sfx lpfx=p3-bringup-b
  while [ $# -gt 0 ]; do
    case "$1" in
      --check-only) check_only=1; shift ;;
      --variant) variant=$2; opts+=("$1" "$2"); shift 2 ;;
      --payload-root|--qemu-volume|--modules|--append|--device-props|--wait|--timeout)
        opts+=("$1" "$2"); shift 2 ;;
      --log-prefix) lpfx=$2; opts+=("$1" "$2"); shift 2 ;;
      -*) echo "final-b.sh: unknown option $1" >&2; return 2 ;;
      *) names+=("$1"); shift ;;
    esac
  done
  [ ${#names[@]} -gt 0 ] || names=(scenario-static scenario-dl scenario-vendor abi cli scenario-static-topo2)
  sfx=""; [ "$variant" = base ] || sfx="-$variant"
  local sum=$S/logs/$lpfx-final$sfx.log
  if [ "$check_only" = 0 ]; then
    for n in "${names[@]}"; do
      bash "$HERE/run-b.sh" ${opts[@]+"${opts[@]}"} --rep 1 "$n" > "$S/out/p3/b/.final-$n$sfx-1.txt" 2>&1 &
      sleep 2
      bash "$HERE/run-b.sh" ${opts[@]+"${opts[@]}"} --rep 2 "$n" > "$S/out/p3/b/.final-$n$sfx-2.txt" 2>&1 &
      wait
    done
  fi
  {
    echo "# final-b.sh $(date -u +%FT%TZ) variant=$variant names: ${names[*]}"
    for n in "${names[@]}"; do
      d=$S/out/p3/b/$n$sfx
      check_one "$d" "$n"
    done
  } | tee "$sum"
}

# check_one RUNDIR NAME: rep1 (RUNDIR) vs rep2 (RUNDIR/rerun)
check_one() {
  local d=$1 n=$2 r1 r2 f ok=1 line
  r1=$d; r2=$d/rerun
  {
    echo "# determinism check $(date -u +%FT%TZ): $n rep1 vs rep2"
    for f in "$r1" "$r2"; do
      echo "run ${f#"$S"/}: $(grep -a '^\[bringup\] verdict' "$f/serial.log" 2>/dev/null | tail -1) $(grep -a -m1 '^# qemu' "$f/serial.log" 2>/dev/null | grep -o 'binary sha256 [0-9a-f]*') $(grep -a -m1 '^# initramfs' "$f/serial.log" 2>/dev/null | grep -o 'sha256 [0-9a-f]*' | head -1)"
    done
    if diff <(grep -av -e '^# ' -e '^\[bringup\]' "$r1/serial.log") <(grep -av -e '^# ' -e '^\[bringup\]' "$r2/serial.log") > /dev/null 2>&1; then
      echo "serial log (without header/trailer): IDENTICAL ($(grep -avc -e '^# ' -e '^\[bringup\]' "$r1/serial.log") lines)"
    else
      echo "serial log (without header/trailer): DIFFERENT"; ok=0
      diff <(grep -av -e '^# ' -e '^\[bringup\]' "$r1/serial.log") <(grep -av -e '^# ' -e '^\[bringup\]' "$r2/serial.log") | head -20 | sed 's/^/  | /'
    fi
    if cmp -s "$r1/$n.transcript" "$r2/$n.transcript"; then
      echo "transcript (raw): IDENTICAL ($(wc -l < "$r1/$n.transcript" | tr -d ' ') lines, sha256 $(shasum -a 256 "$r1/$n.transcript" | cut -c1-16))"
    else
      echo "transcript (raw): DIFFERENT"; ok=0
    fi
    for f in driver.out driver.rc strace.norm abi.results cli.txt test_host.txt env.txt; do
      [ -f "$r1/$f" ] || [ -f "$r2/$f" ] || continue
      if cmp -s "$r1/$f" "$r2/$f"; then echo "$f: IDENTICAL"; else echo "$f: DIFFERENT"; ok=0; fi
    done
    echo "verdict: $([ "$ok" = 1 ] && echo DETERMINISTIC || echo NOT-DETERMINISTIC)"
  } > "$d/determinism.txt" 2>&1
  line="$(printf '%-24s %s' "$n" "$(tail -1 "$d/determinism.txt")")"
  echo "$line"
  grep -E 'DIFFERENT|^run ' "$d/determinism.txt" | sed 's/^/    /'
}

main "$@"; exit $?   # one line: parsed completely before main runs
