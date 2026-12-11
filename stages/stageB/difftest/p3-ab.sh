#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# p3-ab.sh - P3 differential test, pair a-b: configuration (a) stock GKI 6.12.58-android16-6 +
# 13 stock copro modules versus (b) mainline 6.12.58-stageb + the clean-room drivers, both on the
# frozen device model of qemu/MODEL_VERSION (docs/p3-diff.md). Owner: p3-ab. No boots: it
# compares existing run directories (out/p3/a/<run> from qemu/test/p3/ref-a-run.sh, out/p3/b/<run>
# from drivers/test/p3/run-b.sh / final-b.sh).
#
#   difftest/p3-ab.sh [--all]
#
# Per run name (the P3 matrix; --all adds the supplementary pairs):
#   logs/p3-ab-cmp-<name>.log         difftest/compare.sh --pair a-b (semantic: P3 verdict)
#   logs/p3-ab-cmp-<name>-strict.log  difftest/compare.sh --pair a-b --strict (information)
#   out/p3/ab/<name>/{semantic,strict}/  compare.sh --out (report + normalised inputs)
#   out/p3/ab/<name>/raw-tdiff.txt    qemu/test/tdiff.py --raw (one global sequence)
#   out/p3/ab/<name>/rawcat.txt       difftest/p3-rawcat.py (raw differences by category)
# Summary: logs/p3-ab-summary.log, raw categories of all runs: logs/p3-ab-rawcat.log.
# Exit: 0 when every P3-matrix run name PASSes (semantic), 1 otherwise.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../env.sh
source "$HERE/../env.sh"
set +e   # env.sh enables errexit; every exit status below is collected explicitly
ALL=0
[ "${1:-}" = --all ] && ALL=1
A=$OUT_DIR/p3/a B=$OUT_DIR/p3/b AB=$OUT_DIR/p3/ab
SUM=$LOG_DIR/p3-ab-summary.log RAWLOG=$LOG_DIR/p3-ab-rawcat.log
mkdir -p "$AB"
# name | a run | b run | role (P3 = matrix entry, sup = supplementary)
MATRIX="scenario-static|scenario-static|scenario-static|P3
scenario-dlopen|scenario-dl|scenario-dl|P3
scenario-vendor|scenario-vendor|scenario-vendor|P3
abi|abi-common|abi-common|P3
cli|cli|cli|P3
scenario-static-topo2|scenario-static-topo2|scenario-static-topo2|P3"
SUP="abi-noend|abi|abi-notraps|sup
abi-traps|abi|abi|sup
scenario-static-debug|scenario-static|scenario-static-debug|sup
scenario-dlopen-debug|scenario-dl|scenario-dl-debug|sup
scenario-vendor-debug|scenario-vendor|scenario-vendor-debug|sup
cli-debug|cli|cli-debug|sup
abi-traps-debug|abi|abi-debug|sup"
[ "$ALL" = 0 ] || MATRIX="$MATRIX
$SUP"

MV_BIN=$(sed -n 's/^qemu_binary_sha256=//p' "$STAGEB_DIR/qemu/MODEL_VERSION")
{
  echo "# p3-ab.sh $(date -u +%FT%TZ)  pair a-b"
  echo "# model: $(bash "$STAGEB_DIR/qemu/test/p3/model-version.sh" --check 2>&1 | tail -1)"
  echo "# tools: compare.sh $(shasum -a 256 "$HERE/compare.sh" | cut -c1-16) payload-norm.py $(shasum -a 256 "$HERE/payload-norm.py" | cut -c1-16) tnorm.py $(shasum -a 256 "$STAGEB_DIR/qemu/test/tnorm.py" | cut -c1-16) tdiff.py $(shasum -a 256 "$STAGEB_DIR/qemu/test/tdiff.py" | cut -c1-16) tdiff-allow.txt $(grep -cE '^(stream|field|record|xevent) ' "$STAGEB_DIR/qemu/test/tdiff-allow.txt") entries"
  printf '%-22s %-4s %-22s %-24s %-9s %-9s %-10s %s\n' name role a-run b-run semantic strict raw "raw changed a/b"
} > "$SUM"
: > "$RAWLOG"
fail=0
while IFS='|' read -r name ar br role; do
  da=$A/$ar db=$B/$br o=$AB/$name
  if [ ! -d "$da" ] || [ ! -d "$db" ]; then
    printf '%-22s %-4s %-22s %-24s %s\n' "$name" "$role" "$ar" "$br" "MISSING RUN DIR" >> "$SUM"
    [ "$role" != P3 ] || fail=1
    continue
  fi
  rm -rf "$o"; mkdir -p "$o"
  # model binary of both runs must be the frozen one
  for d in "$da" "$db"; do
    q=$(grep -a -m1 '^# qemu:' "$d/serial.log" | sed -n 's/.*binary sha256 \([0-9a-f]*\).*/\1/p')
    case "$MV_BIN" in "$q"*) ;; *) echo "WARNING $name: $d runs QEMU $q, MODEL_VERSION $MV_BIN" >> "$SUM" ;; esac
  done
  bash "$HERE/compare.sh" --pair a-b --out "$o/semantic" "$da" "$db" < /dev/null > "$LOG_DIR/p3-ab-cmp-$name.log" 2>&1
  rs=$?
  bash "$HERE/compare.sh" --pair a-b --strict --out "$o/strict" "$da" "$db" < /dev/null > "$LOG_DIR/p3-ab-cmp-$name-strict.log" 2>&1
  rt=$?
  ta=$(ls "$da"/*.transcript | head -1) tb=$(ls "$db"/*.transcript | head -1)
  python3 -I "$STAGEB_DIR/qemu/test/tdiff.py" --raw --max-lines 400 "$ta" "$tb" < /dev/null > "$o/raw-tdiff.txt" 2>&1
  rr=$?
  python3 -I "$HERE/p3-rawcat.py" --examples 2 "$ta" "$tb" < /dev/null > "$o/rawcat.txt" 2>&1
  { echo "######## $name ($ar vs $br)"; cat "$o/rawcat.txt"; echo; } >> "$RAWLOG"
  v() { case $1 in 0) echo PASS ;; 1) echo FAIL ;; *) echo "INCOMPL($1)" ;; esac; }
  rv() { case $1 in 0) echo IDENTICAL ;; 1) echo DIFFERENT ;; *) echo "ERROR($1)" ;; esac; }
  chg=$(sed -n 's/^aligned equal records: [0-9]*; changed: a \([0-9]*\), b \([0-9]*\)$/\1\/\2/p' "$o/rawcat.txt")
  printf '%-22s %-4s %-22s %-24s %-9s %-9s %-10s %s\n' "$name" "$role" "$ar" "$br" "$(v $rs)" "$(v $rt)" "$(rv $rr)" "${chg:-0/0}" >> "$SUM"
  sed -n '/^--- summary/,$p' "$LOG_DIR/p3-ab-cmp-$name.log" | sed 's/^/      /' >> "$SUM"
  [ "$role" != P3 ] || [ "$rs" = 0 ] || fail=1
done < <(echo "$MATRIX")
echo "# P3 matrix verdict: $([ "$fail" = 0 ] && echo 'PASS (every run name identical or only allow-listed / info-only differences)' || echo FAIL)" >> "$SUM"
cat "$SUM"
exit "$fail"
