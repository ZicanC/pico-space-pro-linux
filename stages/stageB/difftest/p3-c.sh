#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# p3-c.sh - P3 differential test for configuration (c) = stock GKI 6.12.58-android16-6 + the
# clean-room drivers built via the ACK route (drivers/test/p3/run-c.sh), pairs a-c and b-c, all
# on the frozen device model of qemu/MODEL_VERSION (docs/p3-diff.md, section "配置 (c)").
# Owner: p3-c. Template: difftest/p3-ab.sh. No boots: compares existing run directories
# out/p3/a/<run> (ref-a / p3-ab), out/p3/b/<run> (bringup-b / p3-ab), out/p3/c/<run> (p3-c).
#
#   difftest/p3-c.sh [--all]
#
# Per pair P (a-c, b-c) and run name (the P3 matrix; --all adds the supplementary pairs):
#   logs/p3-c-cmp-P-<name>.log            difftest/compare.sh --pair P (semantic: P3 verdict)
#   logs/p3-c-cmp-P-<name>-strict.log     compare.sh --pair P --strict (information)
#   out/p3/c/cmp/P/<name>/{semantic,strict}/   compare.sh --out
#   out/p3/c/cmp/P/<name>/raw-tdiff.txt   qemu/test/tdiff.py --raw
#   out/p3/c/cmp/P/<name>/rawcat.txt      difftest/p3-rawcat.py (raw differences by category)
# Summary: logs/p3-c-summary.log; raw categories: logs/p3-c-rawcat.log.
# The first run of each pair is the reference side (a for a-c, b for b-c).
# Exit: 0 when every P3-matrix entry of both pairs PASSes (semantic), 1 otherwise.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../env.sh
source "$HERE/../env.sh"
set +e   # env.sh enables errexit; every exit status below is collected explicitly
ALL=0
[ "${1:-}" = --all ] && ALL=1
P3=$OUT_DIR/p3 CMP=$OUT_DIR/p3/c/cmp
SUM=$LOG_DIR/p3-c-summary.log RAWLOG=$LOG_DIR/p3-c-rawcat.log
mkdir -p "$CMP"
# pair | name | first run (config/dir) | second run (config/dir) | role
MATRIX="a-c|scenario-static|a/scenario-static|c/scenario-static|P3
a-c|scenario-dlopen|a/scenario-dl|c/scenario-dl|P3
a-c|scenario-vendor|a/scenario-vendor|c/scenario-vendor|P3
a-c|abi|a/abi-common|c/abi-common|P3
a-c|cli|a/cli|c/cli|P3
a-c|scenario-static-topo2|a/scenario-static-topo2|c/scenario-static-topo2|P3
b-c|scenario-static|b/scenario-static|c/scenario-static|P3
b-c|scenario-dlopen|b/scenario-dl|c/scenario-dl|P3
b-c|scenario-vendor|b/scenario-vendor|c/scenario-vendor|P3
b-c|abi|b/abi-common|c/abi-common|P3
b-c|cli|b/cli|c/cli|P3
b-c|scenario-static-topo2|b/scenario-static-topo2|c/scenario-static-topo2|P3"
SUP="a-c|abi-noend|a/abi|c/abi-notraps|sup
a-c|abi-traps|a/abi|c/abi|sup
b-c|abi-traps|b/abi|c/abi|sup
b-c|abi-notraps|b/abi-notraps|c/abi-notraps|sup"
[ "$ALL" = 0 ] || MATRIX="$MATRIX
$SUP"

MV_BIN=$(sed -n 's/^qemu_binary_sha256=//p' "$STAGEB_DIR/qemu/MODEL_VERSION")
{
  echo "# p3-c.sh $(date -u +%FT%TZ)  pairs a-c, b-c"
  echo "# model: $(bash "$STAGEB_DIR/qemu/test/p3/model-version.sh" --check 2>&1 | tail -1)"
  echo "# tools: compare.sh $(shasum -a 256 "$HERE/compare.sh" | cut -c1-16) payload-norm.py $(shasum -a 256 "$HERE/payload-norm.py" | cut -c1-16) tnorm.py $(shasum -a 256 "$STAGEB_DIR/qemu/test/tnorm.py" | cut -c1-16) tdiff.py $(shasum -a 256 "$STAGEB_DIR/qemu/test/tdiff.py" | cut -c1-16) tdiff-allow.txt $(grep -cE '^(stream|field|record|xevent) ' "$STAGEB_DIR/qemu/test/tdiff-allow.txt") entries"
  printf '%-4s %-22s %-4s %-26s %-26s %-9s %-9s %-10s %s\n' pair name role first second semantic strict raw "raw changed 1st/2nd"
} > "$SUM"
: > "$RAWLOG"
fail=0
v() { case $1 in 0) echo PASS ;; 1) echo FAIL ;; *) echo "INCOMPL($1)" ;; esac; }
rv() { case $1 in 0) echo IDENTICAL ;; 1) echo DIFFERENT ;; *) echo "ERROR($1)" ;; esac; }
while IFS='|' read -r pair name r1 r2 role; do
  d1=$P3/$r1 d2=$P3/$r2 o=$CMP/$pair/$name
  if [ ! -d "$d1" ] || [ ! -d "$d2" ]; then
    printf '%-4s %-22s %-4s %-26s %-26s %s\n' "$pair" "$name" "$role" "$r1" "$r2" "MISSING RUN DIR" >> "$SUM"
    [ "$role" != P3 ] || fail=1
    continue
  fi
  rm -rf "$o"; mkdir -p "$o"
  for d in "$d1" "$d2"; do
    q=$(grep -a -m1 '^# qemu:' "$d/serial.log" | sed -n 's/.*binary sha256 \([0-9a-f]*\).*/\1/p')
    case "$MV_BIN" in "$q"*) ;; *) echo "WARNING $pair $name: $d runs QEMU $q, MODEL_VERSION $MV_BIN" >> "$SUM" ;; esac
  done
  lg=$LOG_DIR/p3-c-cmp-$pair-$name
  bash "$HERE/compare.sh" --pair "$pair" --out "$o/semantic" "$d1" "$d2" < /dev/null > "$lg.log" 2>&1
  rs=$?
  bash "$HERE/compare.sh" --pair "$pair" --strict --out "$o/strict" "$d1" "$d2" < /dev/null > "$lg-strict.log" 2>&1
  rt=$?
  t1=$(ls "$d1"/*.transcript | head -1) t2=$(ls "$d2"/*.transcript | head -1)
  python3 -I "$STAGEB_DIR/qemu/test/tdiff.py" --raw --max-lines 400 "$t1" "$t2" < /dev/null > "$o/raw-tdiff.txt" 2>&1
  rr=$?
  python3 -I "$HERE/p3-rawcat.py" --examples 2 "$t1" "$t2" < /dev/null > "$o/rawcat.txt" 2>&1
  { echo "######## $pair $name ($r1 vs $r2)"; cat "$o/rawcat.txt"; echo; } >> "$RAWLOG"
  chg=$(sed -n 's/^aligned equal records: [0-9]*; changed: a \([0-9]*\), b \([0-9]*\)$/\1\/\2/p' "$o/rawcat.txt")
  printf '%-4s %-22s %-4s %-26s %-26s %-9s %-9s %-10s %s\n' "$pair" "$name" "$role" "$r1" "$r2" "$(v $rs)" "$(v $rt)" "$(rv $rr)" "${chg:-0/0}" >> "$SUM"
  sed -n '/^--- summary/,$p' "$lg.log" | sed 's/^/      /' >> "$SUM"
  [ "$role" != P3 ] || [ "$rs" = 0 ] || fail=1
done < <(echo "$MATRIX")
echo "# P3 a-c / b-c matrix verdict: $([ "$fail" = 0 ] && echo 'PASS (every entry identical or only info-only differences)' || echo FAIL)" >> "$SUM"
cat "$SUM"
exit "$fail"
