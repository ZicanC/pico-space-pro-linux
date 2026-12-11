#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# final-c.sh - final P3 configuration (c) runs (stock GKI + clean-room drivers, run-c.sh): every
# NAME twice (rep 1 -> out/p3/c/<NAME>/, rep 2 -> out/p3/c/<NAME>/rerun/), then a determinism
# check per NAME (serial log without the '# ' header / '[bringup]' trailer, raw transcript,
# extracted results) -> out/p3/c/<NAME>/determinism.txt; summary logs/<prefix>-final.log.
#
#   drivers/test/p3/final-c.sh [--check-only] [--log-prefix P] [run-c.sh options] [NAME...]
#
# Default NAMEs: scenario-static scenario-dl scenario-vendor abi-common cli scenario-static-topo2
# abi abi-notraps (the P3 matrix names + the two supplementary abi variants). --log-prefix
# (default p3-c) names the summary; the per-run logs are logs/<P>-run-<NAME>[-rep2].log.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../../.." && pwd)"
main() {
  local check_only=0 opts=() names=() n lpfx=p3-c
  while [ $# -gt 0 ]; do
    case "$1" in
      --check-only) check_only=1; shift ;;
      --log-prefix) lpfx=$2; shift 2 ;;
      --payload-root|--qemu-volume|--modules|--timeout) opts+=("$1" "$2"); shift 2 ;;
      -*) echo "final-c.sh: unknown option $1" >&2; return 2 ;;
      *) names+=("$1"); shift ;;
    esac
  done
  [ ${#names[@]} -gt 0 ] || names=(scenario-static scenario-dl scenario-vendor abi-common cli scenario-static-topo2 abi abi-notraps)
  local sum=$S/logs/$lpfx-final.log
  mkdir -p "$S/out/p3/c"
  if [ "$check_only" = 0 ]; then
    for n in "${names[@]}"; do
      bash "$HERE/run-c.sh" ${opts[@]+"${opts[@]}"} --log-prefix "$lpfx-run" --rep 1 "$n" > "$S/out/p3/c/.final-$n-1.txt" 2>&1 &
      sleep 2
      bash "$HERE/run-c.sh" ${opts[@]+"${opts[@]}"} --log-prefix "$lpfx-run" --rep 2 "$n" > "$S/out/p3/c/.final-$n-2.txt" 2>&1 &
      wait
    done
  fi
  {
    echo "# final-c.sh $(date -u +%FT%TZ) names: ${names[*]}"
    for n in "${names[@]}"; do check_one "$S/out/p3/c/$n" "$n"; done
  } | tee "$sum"
}

# check_one RUNDIR NAME: rep1 (RUNDIR) vs rep2 (RUNDIR/rerun)
check_one() {
  local d=$1 n=$2 r1 r2 f ok=1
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
  printf '%-24s %s\n' "$n" "$(tail -1 "$d/determinism.txt")"
  grep -E 'DIFFERENT|^run ' "$d/determinism.txt" | sed 's/^/    /'
}

main "$@"; exit $?   # one line: parsed completely before main runs
