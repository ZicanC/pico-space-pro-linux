#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# p3-fix.sh - final P3 matrix after the fix phase (key: fix, docs/p3-fixes.md, docs/p3-diff.md):
# compares the run directories out/p3/{a,b,c}/<name>/ without booting anything.
#
#   difftest/p3-fix.sh [NAME...]
#
# Per run name and pair (a-b, a-c, b-c):
#   1. difftest/compare.sh --pair P --name NAME (semantic: the verdict; userspace allow-list,
#      boot module checks, payload_rc, readiness-latency bound, tdiff with N12 counts and regs);
#   2. compare.sh --strict (global order, mode=, regs compare; information);
#   3. tdiff --semantic --no-cut --batch-tolerance (the whole transcript including the poweroff
#      teardown: .shutdown parity, fix A4/V10; information).
# N12 counters: all three use the batching tolerance of the P3 rule O-2 (docs/p3-fixes.md
# section 7; compare.sh default): the notification-batching counters (vq0 kick / kick word,
# vq0 notify / notify word, MSI 11) may differ by max(1, 5 %), both sides non-zero; every
# tolerated delta is printed below its matrix row as an info line ('batching (info)'), never
# counted. All other counters and the allow-list stay exact.
# Plus the determinism verdict of each configuration (rep 1 vs rep 2, determinism.txt of
# final-b.sh / final-c.sh, computed here for (a)).
# Output: logs/p3-fix-cmp-<pair>-<name>[-strict|-nocut].log, out/p3/fix/cmp/<pair>/<name>/,
#         summary logs/p3-fix-summary.log. Exit 0 when every semantic verdict is PASS.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/.." && pwd)"
source "$S/env.sh"
set +e          # env.sh sets -e; every step here reports instead of aborting
NAMES=("$@")
[ ${#NAMES[@]} -gt 0 ] || NAMES=(scenario-static scenario-dl scenario-vendor scenario-vendor-sysext
                               abi-common cli scenario-static-topo2 abi-disruptive abi-exhaustive)
SUM=$S/logs/p3-fix-summary.log
C=$S/out/p3/fix/cmp
fail=0
npass=0 nuncut=0 nstrictbc=0 ndet=0 nbatch=0 ntot=0
# tolerated batching deltas of one tdiff output: "key a N / b M; ..."
btol() { sed -n 's/^ *count \(.*\): a \([0-9]*\), b \([0-9]*\) - within the batching tolerance [0-9]* (info)$/\1 a \2 \/ b \3/p' "$1" |
         awk 'NR > 1 { printf "; " } { printf "%s", $0 }'; }
det() {   # cfg name -> determinism verdict
  local d=$S/out/p3/$1/$2 ok=1 f
  [ -d "$d/rerun" ] || { echo "no rerun"; return; }
  if [ "$1" = a ]; then
    diff -q <(grep -av -e '^# ' -e '^\[bringup\]' "$d/serial.log") \
            <(grep -av -e '^# ' -e '^\[bringup\]' "$d/rerun/serial.log") > /dev/null || ok=0
    cmp -s "$d/$2.transcript" "$d/rerun/$2.transcript" || ok=0
    for f in driver.out driver.rc strace.norm abi.results cli.txt env.txt; do
      [ -f "$d/$f" ] || continue
      cmp -s "$d/$f" "$d/rerun/$f" || ok=0
    done
    [ $ok = 1 ] && echo DETERMINISTIC || echo NOT-DETERMINISTIC
  else
    tail -1 "$d/determinism.txt" 2>/dev/null | sed 's/^verdict: //'
  fi
}
{
  echo "# p3-fix.sh $(date -u +%FT%TZ)"
  bash "$S/qemu/test/p3/model-version.sh" --check 2>&1 | sed 's/^/# /'
  echo "# compare.sh $(shasum -a 256 "$S/difftest/compare.sh" | cut -c1-16)  tnorm $(shasum -a 256 "$S/qemu/test/tnorm.py" | cut -c1-16)  tdiff $(shasum -a 256 "$S/qemu/test/tdiff.py" | cut -c1-16)  tdiff-allow $(shasum -a 256 "$S/qemu/test/tdiff-allow.txt" | cut -c1-16) ($(grep -cvE '^[[:space:]]*(#|$)' "$S/qemu/test/tdiff-allow.txt") entries)  userspace-allow $(shasum -a 256 "$S/difftest/userspace-allow.txt" | cut -c1-16)"
  echo "# N12 rule O-2 (docs/p3-fixes.md section 7): batching counters with tdiff --batch-tolerance (semantic, strict, uncut); tolerated deltas listed as info"
  printf '%-22s %-6s %-36s %-9s %-24s %s\n' NAME PAIR "SEMANTIC (verdict)" STRICT "UNCUT (tdiff --no-cut)" "DETERMINISM a/b/c"
  for n in "${NAMES[@]}"; do
    dd="$(det a "$n")/$(det b "$n")/$(det c "$n")"
    for x in a b c; do [ "$(det $x "$n")" = DETERMINISTIC ] && ndet=$((ndet + 1)); done
    for p in a-b a-c b-c; do
      x=${p%-*} y=${p#*-}
      A=$S/out/p3/$x/$n B=$S/out/p3/$y/$n
      if [ ! -d "$A" ] || [ ! -d "$B" ]; then
        printf '%-22s %-6s %s\n' "$n" "$p" "MISSING run dir"; fail=1; ntot=$((ntot + 1)); continue
      fi
      mkdir -p "$C/$p/$n"
      bash "$S/difftest/compare.sh" --pair "$p" --name "$n" --out "$C/$p/$n/semantic" "$A" "$B" \
        > "$S/logs/p3-fix-cmp-$p-$n.log" 2>&1
      rc=$?
      v=$(grep -a '^verdict:' "$S/logs/p3-fix-cmp-$p-$n.log" | tail -1 | sed 's/verdict: //')
      tr=$(grep -a '^transcript ' "$S/logs/p3-fix-cmp-$p-$n.log" | tail -1 | sed 's/^transcript *//' | cut -c1-30)
      ua=$(grep -a '^uallow ' "$S/logs/p3-fix-cmp-$p-$n.log" | tail -1 | sed 's/^uallow *//')
      ntot=$((ntot + 1))
      if [ "$rc" = 0 ]; then npass=$((npass + 1)); else fail=1; fi
      bash "$S/difftest/compare.sh" --strict --pair "$p" --name "$n" --out "$C/$p/$n/strict" "$A" "$B" \
        > "$S/logs/p3-fix-cmp-$p-$n-strict.log" 2>&1
      sv=$(grep -a '^verdict:' "$S/logs/p3-fix-cmp-$p-$n-strict.log" | tail -1 | sed 's/verdict: //')
      [ "$p" != b-c ] || [ "$sv" != PASS ] || nstrictbc=$((nstrictbc + 1))
      python3 -I "$S/qemu/test/tdiff.py" --semantic --no-cut --batch-tolerance --label-a "$x" --label-b "$y" \
        "$A/$n.transcript" "$B/$n.transcript" > "$S/logs/p3-fix-cmp-$p-$n-nocut.log" 2>&1
      nv=$(grep -a '^verdict:' "$S/logs/p3-fix-cmp-$p-$n-nocut.log" | tail -1 | sed 's/verdict: //' | cut -c1-24)
      [ "$nv" != IDENTICAL ] || nuncut=$((nuncut + 1))
      printf '%-22s %-6s %-36s %-9s %-24s %s\n' "$n" "$p" "$v ($tr)" "$sv" "$nv" "$dd"
      [ -z "$ua" ] || printf '%-29s userspace allow-list: %s\n' "" "$ua"
      # tolerated batching deltas (O-2), semantic / strict / uncut: info lines, not counted
      bs=$(btol "$S/logs/p3-fix-cmp-$p-$n.log") bt=$(btol "$S/logs/p3-fix-cmp-$p-$n-strict.log") bu=$(btol "$S/logs/p3-fix-cmp-$p-$n-nocut.log")
      if [ -n "$bs$bt$bu" ]; then
        nbatch=$((nbatch + 1))
        printf '%-29s batching (info): %s\n' "" "${bs:-none}"
        [ "$bt" = "$bs" ] || printf '%-29s batching (info, strict): %s\n' "" "${bt:-none}"
        [ "$bu" = "$bs" ] || printf '%-29s batching (info, uncut): %s\n' "" "${bu:-none}"
      fi
    done
  done
  echo "overall: $([ $fail = 0 ] && echo PASS || echo FAIL) (semantic $npass/$ntot PASS, uncut $nuncut/$ntot IDENTICAL, strict b-c $nstrictbc/${#NAMES[@]} PASS, determinism $ndet/$((3 * ${#NAMES[@]})), batching tolerance used (info) in $nbatch of $ntot pairs)"
  exit $fail     # the block runs in a pipeline subshell: its status is the script's status
} | tee "$SUM"
exit "${PIPESTATUS[0]}"
