#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# b8-regress.sh - B8: proof that the kernel APIs added to psl_literpc / psl_litequeue leave the
# existing behaviour alone (docs/b8-driver.md section 6). For every P3 run name and for the
# configurations (b) and (c) it boots twice on the same QEMU binary with the DEFAULT module
# list (no sensor modules):
#   old  the modules of the published P3 run (out/p3/{b,c}/<NAME>/modules.list: the
#        content-addressed .ko snapshots from before the change)
#   new  the modules of out/drivers (current build)
# and compares user-visible results and transcripts (tdiff with the options of
# difftest/compare.sh). Nothing below out/p3 is written.
#
#   drivers/test/p3/b8-regress.sh run [--configs "b c"] [NAME...]   boots -> out/b8/regress/
#   drivers/test/p3/b8-regress.sh report                            -> stdout (logs/b8-drv-regress.log)
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=../../../env.sh
source "$S/env.sh"
set +e   # every comparison is evaluated, failures are counted
cd "$S"
R=$OUT_DIR/b8/regress
ALL="scenario-static scenario-dl scenario-vendor scenario-vendor-sysext abi-common cli scenario-static-topo2 abi-disruptive abi-exhaustive"

run() {
  local cfgs="b c" n
  if [ "${1:-}" = --configs ]; then cfgs=$2; shift 2; fi
  [ $# -gt 0 ] || set -- $ALL
  mkdir -p "$R/b-old" "$R/b-new" "$R/c-old" "$R/c-new"
  for n in "$@"; do
    case " $cfgs " in *" b "*)
      bash "$HERE/run-b.sh" --payload-root out/p3/a/payload --out "$R/b-old/$n" --modules "out/p3/b/$n/modules.list" --log-prefix b8-regress-b-old "$n" > /dev/null 2>&1; echo "b-old $n rc=$?"
      bash "$HERE/run-b.sh" --payload-root out/p3/a/payload --out "$R/b-new/$n" --log-prefix b8-regress-b-new "$n" > /dev/null 2>&1; echo "b-new $n rc=$?" ;;
    esac
    case " $cfgs " in *" c "*)
      bash "$HERE/run-c.sh" --out-root "$R/c-old" --modules "out/p3/c/$n/modules.list" --log-prefix b8-regress-c-old "$n" > /dev/null 2>&1; echo "c-old $n rc=$?"
      bash "$HERE/run-c.sh" --out-root "$R/c-new" --log-prefix b8-regress-c-new "$n" > /dev/null 2>&1; echo "c-new $n rc=$?" ;;
    esac
  done
}

# transcript without line numbers, LiteRPC seqno byte and time stamps
mask() { sed -E 's/^[0-9]+ //; s/data=[0-9a-f]{2}/data=??/; s/ sha=[0-9a-f]+/ sha=?/; s/ (ts|vts|t|now)=[0-9a-fx]+/ \1=?/g; s/ @[0-9]+$//' "$1"; }

report() {
  local tot=0 bad=0 cfg d n a b ok qa qb f mode o v la lb raw msk
  echo "# B8 regression: default module lists (no sensor modules), modules before the B8 change (old:"
  echo "# the .ko snapshots of out/p3/{b,c}/<name>/modules.list) vs after it (new: out/drivers), same QEMU binary"
  echo "# $(date -u +%FT%TZ)"
  for cfg in b c; do
    for d in "$R/$cfg-new"/*/; do
      n=$(basename "$d"); a=$R/$cfg-old/$n; b=$R/$cfg-new/$n
      [ -f "$a/$n.transcript" ] && [ -f "$b/$n.transcript" ] || { echo "== $cfg $n: INCOMPLETE"; bad=$((bad + 1)); continue; }
      tot=$((tot + 1)); ok=1
      qa=$(grep -ao 'binary sha256 [0-9a-f]*' "$a/serial.log" | head -1); qb=$(grep -ao 'binary sha256 [0-9a-f]*' "$b/serial.log" | head -1)
      echo "== $cfg $n: qemu old [$qa] new [$qb]"
      [ "$qa" = "$qb" ] || { echo "   QEMU binaries differ: pair not comparable"; ok=0; }
      echo "   psl_liteipc / psl_literpc / psl_litequeue sha256: old $(grep -o '[0-9a-f]\{64\}/psl_lite[a-z]*' "$a/modules.list" | cut -c1-8 | tr '\n' ' ')new $(grep -o '[0-9a-f]\{64\}/psl_lite[a-z]*' "$b/modules.list" | cut -c1-8 | tr '\n' ' ')"
      for f in driver.out driver.rc strace.norm abi.results test_host.txt; do
        [ -f "$a/$f" ] || continue
        if cmp -s "$a/$f" "$b/$f"; then echo "   $f: byte-identical"; else echo "   $f: DIFFERENT"; ok=0; fi
      done
      if [ -f "$a/cli.txt" ]; then
        if cmp -s <(sed 's/^ts=[0-9]*/ts=T/' "$a/cli.txt") <(sed 's/^ts=[0-9]*/ts=T/' "$b/cli.txt"); then
          echo "   cli.txt: identical after masking the pose timestamps (virtual time)"
        else echo "   cli.txt: DIFFERENT"; ok=0; fi
      fi
      # --batch-tolerance: the default of difftest/compare.sh (O-2, docs/p3-fixes.md section 7)
      for mode in "--semantic --batch-tolerance" "--strict --batch-tolerance" "--semantic --no-cut --batch-tolerance"; do
        # shellcheck disable=SC2086
        o=$(python3 qemu/test/tdiff.py $mode "$a/$n.transcript" "$b/$n.transcript" 2>&1)
        v=$(echo "$o" | grep -a '^verdict' | tail -1)
        echo "   tdiff $mode: $v"
        echo "$o" | grep -a 'within the batching tolerance' | sed 's/^/      /'
        case "$v" in *IDENTICAL*) ;; *) ok=0 ;; esac
      done
      la=$(wc -l < "$a/$n.transcript" | tr -d ' '); lb=$(wc -l < "$b/$n.transcript" | tr -d ' ')
      raw=$(diff "$a/$n.transcript" "$b/$n.transcript" | grep -c '^<')
      msk=$(diff <(mask "$a/$n.transcript") <(mask "$b/$n.transcript") | grep -c '^[<>]')
      echo "   raw transcript: $la / $lb lines, $raw line(s) of old differ; $msk line(s) differ after masking the line number, the seqno byte and time stamps"
      [ "$msk" = 0 ] || diff <(mask "$a/$n.transcript") <(mask "$b/$n.transcript") | grep '^[<>]' | cut -c1-120 | sort | uniq -c | sed 's/^/      /'
      if [ "$ok" = 1 ]; then echo "   RESULT: SAME"; else echo "   RESULT: CHECK"; bad=$((bad + 1)); fi
    done
  done
  echo "REGRESS: $tot pair(s), $bad not clean"
  [ "$bad" = 0 ]
}

case "${1:-}" in
  run) shift; run "$@" ;;
  report) report ;;
  *) sed -n '3,/^set -uo/{/^set -uo/!p;}' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
