#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# compare.sh - P3 differential report for two runs (docs/p0-feasibility.md section 8 (h),
# docs/device-spec.md section 14.3, docs/transcript-v2.md section 7).
#
#   difftest/compare.sh [options] RUN_A RUN_B
#
# RUN is a run directory (out/userspace/runs/<name> from difftest/native/run-native.sh, or any
# directory holding the files below) or a bring-up serial log (logs/<name>.log). Per run, first hit:
#   serial log   <dir>/serial.log | 'log:' line of <dir>/summary.txt | logs/<dir name>.log | RUN itself
#   transcript   --transcript-a/-b | <dir>/*.transcript (exactly one) |
#                '[bringup] transcript: /stageb/...' line of the serial log
#   stdout       <dir>/driver.out | <dir>/stdout.txt | PSL PAYLOAD section of the serial log
#                (kernel printk lines removed, then difftest/payload-norm.py stdout: rules U1-U5,
#                docs/p3-diff.md section 3 - the UT ENV section goes to the env info section)
#   strace       <dir>/strace.norm | <dir>/strace.raw normalised by difftest/native/strace-norm.py
#   also         driver.rc, abi.results, cli.txt, test_host.txt (compared when either side has them;
#                cli.txt after payload-norm.py cli = U5 pose time origin)
#                sensor-tap.txt, tsync-tap.txt (stage B8: UT SENSOR-TAP / TSYNC-TAP sections)
#   env          env.txt | UT ENV section: configuration identity, listed as info, not counted
# Sections: boot (psl-init: done with failed=0 and the module count of the run's module list,
# no panic, bring-up verdict, QEMU binary), userspace stdout diff, payload exit codes (driver.rc
# and the psl-init payload_rc), normalised strace diff, ABI/cli results, readiness latency (the
# U3-masked wait values: at most reference + 2000 ms and below 90 % of the 30 s wait limit),
# tdiff --semantic --batch-tolerance, summary verdict. Userspace lines named in difftest/userspace-allow.txt for
# this run name (difftest/uallow.py) are mapped to tokens before the diffs (P3 fix phase,
# docs/p3-fixes.md).
#
# Options
#   --pair LABEL          report label, e.g. a-b | a-c | b-c (P3 configurations: a = stock kernel +
#                         stock modules, b = stageb kernel + our drivers, c = stock kernel + ours)
#   --allow FILE          tdiff allow-list (default qemu/test/tdiff-allow.txt)
#   --strict              tdiff --strict instead of --semantic
#   --exact-counts        compare the N12 batching counters exactly (tdiff without
#                         --batch-tolerance). Default (O-2, docs/p3-fixes.md section 7): tdiff
#                         --batch-tolerance - the notification-batching counters (vq0 kick / (2,0)
#                         kick word 0x1, 0x3, vq0 notify / (4,0) notify words, MSI 11) may differ
#                         by max(1, 5 % of side a) when both sides are non-zero; every tolerated
#                         delta is listed (section 6 and the 'batching (info)' summary line), not
#                         counted. All other counters (vq-used, vq1 kick, ipc-ack, tx-ack MSI ...)
#                         and the allow-list stay exact.
#   --transcript-a FILE / --transcript-b FILE
#   --no-transcript       do not compare device transcripts
#   --out DIR             also write DIR/report.txt and the normalised inputs (DIR/a, DIR/b)
#   --max-lines N         diff lines shown per section (default 80)
#   --no-payload-norm     compare stdout fallback and cli.txt verbatim (no U1-U5)
#   --name NAME           run name for the userspace allow-list (default: directory name of RUN_A)
#   --uallow FILE         userspace allow-list (default difftest/userspace-allow.txt); --no-uallow
#   --no-wait-bound       do not bound the readiness latency (section 5e)
# Exit: 0 PASS (every compared section identical, both boots ok), 1 FAIL (differences),
#       2 INCOMPLETE / error (missing transcript or no userspace output to compare, bad input).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../env.sh
source "$HERE/../env.sh"

PAIR="" ALLOW="" MODE=--semantic TA="" TB="" NOTR=0 OUT="" MAXL=80 PNORM=1 NAME=""
UALLOW="$HERE/userspace-allow.txt" WBOUND=1 BATCH=1
ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --pair) PAIR=$2; shift 2 ;;
    --allow) ALLOW=$2; shift 2 ;;
    --strict) MODE=--strict; shift ;;
    --exact-counts) BATCH=0; shift ;;
    --batch-tolerance) BATCH=1; shift ;;
    --transcript-a) TA=$2; shift 2 ;;
    --transcript-b) TB=$2; shift 2 ;;
    --no-transcript) NOTR=1; shift ;;
    --out) OUT=$2; shift 2 ;;
    --max-lines) MAXL=$2; shift 2 ;;
    --no-payload-norm) PNORM=0; shift ;;
    --name) NAME=$2; shift 2 ;;
    --uallow) UALLOW=$2; shift 2 ;;
    --no-uallow) UALLOW=""; shift ;;
    --no-wait-bound) WBOUND=0; shift ;;
    -h|--help) sed -n '3,/^set -euo/{/^set -euo/!p;}' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*) echo "compare.sh: unknown option $1" >&2; exit 2 ;;
    *) ARGS+=("$1"); shift ;;
  esac
done
[ "${#ARGS[@]}" = 2 ] || { echo "usage: compare.sh [options] RUN_A RUN_B (--help)" >&2; exit 2; }
TOOLS="$STAGEB_DIR/qemu/test"
SNORM="$STAGEB_DIR/difftest/native/strace-norm.py"
PNORMPY="$STAGEB_DIR/difftest/payload-norm.py"
WORK=$(mktemp -d "${TMPDIR:-/tmp}/psl-compare.XXXXXX")
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/a" "$WORK/b"
REPORT="$WORK/report.txt"
: > "$REPORT"
say() { printf '%s\n' "$*" >> "$REPORT"; }

# map a container path (/stageb/...) to the host
host_path() { case "$1" in /stageb/*) echo "$STAGEB_DIR/${1#/stageb/}" ;; *) echo "$1" ;; esac; }

# discover <side> <run> [transcript override]: fills $WORK/<side>/{serial,transcript,...} paths
discover() {
  local side=$1 run=$2 tov=$3 d="" serial="" tr="" f
  if [ -d "$run" ]; then
    d=$run
    if [ -f "$d/serial.log" ]; then serial=$d/serial.log
    elif [ -f "$d/summary.txt" ] && grep -q '^log: ' "$d/summary.txt"; then
      serial=$(host_path "$(sed -n 's/^log: //p' "$d/summary.txt" | head -1)")
    elif [ -f "$LOG_DIR/$(basename "$d").log" ]; then serial=$LOG_DIR/$(basename "$d").log
    fi
  elif [ -f "$run" ]; then
    serial=$run
  else
    echo "compare.sh: $run: no such run directory or log" >&2
    return 2
  fi
  [ -z "$serial" ] || [ -f "$serial" ] || serial=""
  if [ -n "$tov" ]; then tr=$tov
  elif [ -n "$d" ] && [ "$(ls "$d"/*.transcript 2>/dev/null | wc -l | tr -d ' ')" = 1 ]; then tr=$(ls "$d"/*.transcript)
  elif [ -n "$serial" ]; then
    f=$(sed -n 's/^\[bringup\] transcript: \(\/[^ ]*\) .*/\1/p' "$serial" | tail -1)
    [ -z "$f" ] || tr=$(host_path "$f")
  fi
  [ -z "$tr" ] || [ -f "$tr" ] || tr=""
  echo "$d" > "$WORK/$side/dir"; echo "$serial" > "$WORK/$side/serial"; echo "$tr" > "$WORK/$side/transcript"
  # userspace stdout
  if [ -n "$d" ] && [ -f "$d/driver.out" ]; then cp "$d/driver.out" "$WORK/$side/stdout"; echo "$d/driver.out" > "$WORK/$side/stdout.src"
  elif [ -n "$d" ] && [ -f "$d/stdout.txt" ]; then cp "$d/stdout.txt" "$WORK/$side/stdout"; echo "$d/stdout.txt" > "$WORK/$side/stdout.src"
  elif [ -n "$serial" ] && grep -aq '^-----BEGIN PSL PAYLOAD-----' "$serial"; then
    awk '/^-----BEGIN PSL PAYLOAD-----$/{p=1;next} /^-----END PSL PAYLOAD-----$/{p=0} p' "$serial" |
      grep -av -E '^\[ *[0-9]+\.[0-9]+\]' > "$WORK/$side/stdout.raw" || true
    if [ "$PNORM" = 1 ]; then
      python3 -I "$PNORMPY" stdout "$WORK/$side/stdout.raw" "$WORK/$side/stdout" --env-out "$WORK/$side/env.payload" ||
        { echo "compare.sh: payload-norm failed on $serial" >&2; return 2; }
      echo "$serial (PSL PAYLOAD section, printk lines removed, payload-norm U1-U5)" > "$WORK/$side/stdout.src"
    else
      cp "$WORK/$side/stdout.raw" "$WORK/$side/stdout"
      echo "$serial (PSL PAYLOAD section, printk lines removed)" > "$WORK/$side/stdout.src"
    fi
  fi
  # strace
  if [ -n "$d" ] && [ -f "$d/strace.norm" ]; then cp "$d/strace.norm" "$WORK/$side/strace"; echo "$d/strace.norm" > "$WORK/$side/strace.src"
  elif [ -n "$d" ] && [ -f "$d/strace.raw" ] && [ -f "$SNORM" ]; then
    python3 -I "$SNORM" "$d/strace.raw" "$WORK/$side/strace" 2> "$WORK/$side/strace.stats" ||
      { echo "compare.sh: strace-norm failed on $d/strace.raw" >&2; return 2; }
    echo "$d/strace.raw (normalised by difftest/native/strace-norm.py)" > "$WORK/$side/strace.src"
  fi
  for f in driver.rc abi.results cli.txt test_host.txt env.txt sensor-tap.txt tsync-tap.txt; do
    [ -n "$d" ] && [ -f "$d/$f" ] && cp "$d/$f" "$WORK/$side/$f"
  done
  if [ "$PNORM" = 1 ] && [ -f "$WORK/$side/cli.txt" ]; then
    mv "$WORK/$side/cli.txt" "$WORK/$side/cli.txt.raw"
    python3 -I "$PNORMPY" cli "$WORK/$side/cli.txt.raw" "$WORK/$side/cli.txt" ||
      { echo "compare.sh: payload-norm failed on $d/cli.txt" >&2; return 2; }
    echo "$d/cli.txt (payload-norm U5)" > "$WORK/$side/cli.txt.src"
  fi
  [ -f "$WORK/$side/env.txt" ] || [ ! -f "$WORK/$side/env.payload" ] || cp "$WORK/$side/env.payload" "$WORK/$side/env.txt"
  return 0
}

discover a "${ARGS[0]}" "$TA" || exit 2
discover b "${ARGS[1]}" "$TB" || exit 2
get() { cat "$WORK/$1/$2" 2>/dev/null || true; }
[ -n "$NAME" ] || { [ -d "${ARGS[0]}" ] && NAME=$(basename "$(cd "${ARGS[0]}" && pwd)"); } || true
[ "$NAME" != rerun ] || NAME=$(basename "$(dirname "$(cd "${ARGS[0]}" && pwd)")")
UAPPLIED=""
uallow_file() {   # side key
  local f="$WORK/$1/$2"
  [ -n "$UALLOW" ] && [ -n "$NAME" ] && [ -f "$f" ] || return 0
  UALLOW_PAIR="$PAIR" python3 -I "$HERE/uallow.py" "$UALLOW" "$NAME" "$2" "$1" "$f" "$f.ua" 2> "$f.ua.log" ||
    { echo "compare.sh: uallow failed: $(cat "$f.ua.log")" >&2; exit 2; }
  mv "$f.ua" "$f"
  local n; n=$(sed -n 's/^uallow: .* applied //p' "$f.ua.log")
  [ "${n:-0}" = 0 ] || UAPPLIED="$UAPPLIED $1:$2=$n"
}
# psl-init: done: modules ok=N failed=M payload_rc=R -> payload_rc pseudo-file
for s in a b; do
  sl=$(get $s serial)
  [ -n "$sl" ] || continue
  r=$(grep -a -m1 '^psl-init: done' "$sl" | sed -n 's/.*payload_rc=\([0-9-]*\).*/\1/p' || true)
  [ -z "$r" ] || echo "payload_rc=$r" > "$WORK/$s/payload_rc"
done
if [ -n "$UALLOW" ]; then
  python3 -I "$HERE/uallow.py" --check "$UALLOW" || exit 2
  for s in a b; do for k in stdout abi.results cli.txt driver.rc strace payload_rc; do uallow_file $s $k; done; done
fi
# module count expected from the run's module list (run dir modules.list, else run.args --modules)
mods_expected() {
  local d f=""
  d=$(get "$1" dir)
  [ -n "$d" ] || return 0
  if [ -f "$d/modules.list" ]; then f=$d/modules.list
  elif [ -f "$d/run.args" ]; then
    f=$(tr ' ' '\n' < "$d/run.args" | awk 'p { print; exit } $0 == "--modules" { p = 1 }')
    f=$(host_path "$f")
  fi
  [ -n "$f" ] && [ -f "$f" ] || return 0
  grep -cvE '^\s*(#|$)' "$f" || true
}

ndiff=0 incomplete=0 compared_user=0
SUMMARY=()
summ() { SUMMARY+=("$(printf '%-16s %s' "$1" "$2")"); }

say "=== difftest compare $(date -u +%FT%TZ)${PAIR:+  pair $PAIR}"
for s in a b; do
  say "$(echo $s | tr ab AB): run=$( [ $s = a ] && echo "${ARGS[0]}" || echo "${ARGS[1]}")"
  say "   serial log: $(get $s serial | sed "s#^$STAGEB_DIR/##")"
  say "   transcript: $(get $s transcript | sed "s#^$STAGEB_DIR/##")"
done

# ---------------------------------------------------------------- 1. boot
say ""
say "--- 1. boot"
boot_ok=1
qa="" qb="" bstat=()
for s in a b; do
  serial=$(get $s serial)
  if [ -z "$serial" ]; then
    say "$s: no serial log (boot not checked)"
    bstat+=("not checked")
    continue
  fi
  done_l=$(grep -a -m1 '^psl-init: done' "$serial" || true)
  panics=$(grep -ac 'Kernel panic' "$serial" || true)
  mok=$(echo "$done_l" | sed -n 's/.*modules ok=\([0-9]*\).*/\1/p')
  mfail=$(echo "$done_l" | sed -n 's/.* failed=\([0-9]*\).*/\1/p')
  mexp=$(mods_expected $s)
  verdict=$(grep -a '^\[bringup\] verdict=' "$serial" | tail -1 || true)
  q=$(grep -a -m1 '^# qemu:' "$serial" | sed -n 's/.*binary sha256 \([0-9a-f]*\).*/\1/p' || true)
  [ $s = a ] && qa=$q || qb=$q
  kern="" stack=""
  if [ -f "$WORK/$s/env.txt" ]; then
    kern=$(sed -n 's/^kernel=//p' "$WORK/$s/env.txt" | head -1)
    stack=$(sed -n 's/^stack=//p' "$WORK/$s/env.txt" | head -1)
  fi
  say "$s: ${done_l:-NO 'psl-init: done'}; panic lines $panics; ${verdict:-no bring-up verdict}${kern:+; kernel $kern}${stack:+; stack $stack}; qemu ${q:-?}; modules expected ${mexp:-?}"
  bad=""
  [ -n "$done_l" ] || bad="no psl-init done"
  [ "$panics" = 0 ] || bad="${bad:+$bad, }panic"
  [ -z "$done_l" ] || [ "${mfail:-x}" = 0 ] || bad="${bad:+$bad, }module load failed=${mfail:-?}"
  [ -z "$mexp" ] || [ -z "$mok" ] || [ "$mok" = "$mexp" ] || bad="${bad:+$bad, }modules ok=$mok of $mexp"
  if [ -n "$bad" ]; then say "$s: BOOT FAIL ($bad)"; boot_ok=0; bstat+=("FAIL"); else bstat+=("ok"); fi
done
if [ -n "$qa" ] && [ -n "$qb" ] && [ "$qa" != "$qb" ]; then
  say "WARNING: different QEMU binaries ($qa vs $qb): device model differs, transcripts are not comparable"
  summ "qemu binary" "DIFFERENT ($qa / $qb)"
  ndiff=$((ndiff + 1))
fi
if [ "$boot_ok" = 1 ]; then summ boot "${bstat[0]} / ${bstat[1]}"
else summ boot "${bstat[0]} / ${bstat[1]} (see section 1)"; ndiff=$((ndiff + 1)); fi

# ---------------------------------------------------------------- 2-5. userspace files
cmp_file() {   # section-title key label required(0|1)
  local title=$1 key=$2 label=$3 fa="$WORK/a/$2" fb="$WORK/b/$2"
  say ""
  say "--- $title"
  if [ ! -f "$fa" ] && [ ! -f "$fb" ]; then
    say "not present in either run"
    summ "$label" "n/a"
    return 0
  fi
  [ ! -f "$WORK/a/$key.src" ] || say "a: $(sed "s#$STAGEB_DIR/##" "$WORK/a/$key.src")"
  [ ! -f "$WORK/b/$key.src" ] || say "b: $(sed "s#$STAGEB_DIR/##" "$WORK/b/$key.src")"
  if [ ! -f "$fa" ] || [ ! -f "$fb" ]; then
    say "only in $([ -f "$fa" ] && echo a || echo b)"
    summ "$label" "ONLY IN $([ -f "$fa" ] && echo A || echo B)"
    ndiff=$((ndiff + 1))
    return 0
  fi
  compared_user=$((compared_user + 1))
  if diff -q "$fa" "$fb" > /dev/null; then
    say "IDENTICAL ($(wc -l < "$fa" | tr -d ' ') lines)"
    summ "$label" "IDENTICAL"
  else
    local n
    n=$(diff "$fa" "$fb" | grep -c '^[<>]' || true)
    say "DIFFERENT ($n lines)"
    diff -u --label "a/$key" --label "b/$key" "$fa" "$fb" | head -n "$MAXL" | sed 's/^/    /' >> "$REPORT" || true
    summ "$label" "DIFFERENT ($n lines)"
    ndiff=$((ndiff + 1))
  fi
}
cmp_file "2. userspace stdout" stdout "stdout"
cmp_file "3. payload exit code (driver.rc)" driver.rc "exit code"
cmp_file "3b. payload exit status (psl-init payload_rc)" payload_rc "payload_rc"
cmp_file "4. strace (normalised)" strace "strace"
[ ! -f "$WORK/a/strace.stats" ] || say "a: $(cat "$WORK/a/strace.stats")"
[ ! -f "$WORK/b/strace.stats" ] || say "b: $(cat "$WORK/b/strace.stats")"
cmp_file "5a. ABI results (abi.results)" abi.results "abi results"
cmp_file "5b. copro-cli output (cli.txt)" cli.txt "cli"
cmp_file "5c. test_host output" test_host.txt "test_host"
# B8 (docs/b8-integration.md): TAP output of sensor-abi / tsync-abi, byte for byte; listed only
# when a run has them (the P3 run names do not)
for k in sensor-tap.txt tsync-tap.txt; do
  [ ! -f "$WORK/a/$k" ] && [ ! -f "$WORK/b/$k" ] || cmp_file "5c. B8 TAP output ($k)" "$k" "${k%.txt}"
done
# env: configuration identity (kernel / stack / modules / debugfs controls / payload hashes) and
# the /dev snapshot before the payload's device wait; listed, never counted (payload-norm U1)
say ""
say "--- 5d. payload environment (env.txt / UT ENV; info, not counted)"
if [ -f "$WORK/a/env.txt" ] && [ -f "$WORK/b/env.txt" ]; then
  if diff -q "$WORK/a/env.txt" "$WORK/b/env.txt" > /dev/null; then
    say "IDENTICAL"
    summ "env (info)" "IDENTICAL"
  else
    say "DIFFERENT (info only, not counted): $(diff "$WORK/a/env.txt" "$WORK/b/env.txt" | grep -c '^[<>]' || true) lines"
    diff "$WORK/a/env.txt" "$WORK/b/env.txt" | grep '^[<>]' | head -n "$MAXL" | sed 's/^/    /' >> "$REPORT" || true
    summ "env (info)" "DIFFERENT (not counted; devnodes: a '$(sed -n 's/^devnodes=//p' "$WORK/a/env.txt" | sed 's/ *$//')' b '$(sed -n 's/^devnodes=//p' "$WORK/b/env.txt" | sed 's/ *$//')')"
  fi
else
  say "not present in both runs"
  summ "env (info)" "n/a"
fi
# readiness latency: the U3-masked wait values must stay within reference + 2000 ms and below
# 90 % of the 30 s wait limit (P3 fix V6); keys present on one side only are info
say ""
say "--- 5e. readiness latency (U3 wait values; bound: <= reference + 2000 ms, < 27000 ms)"
if [ "$WBOUND" = 1 ] && [ -n "$(get a serial)" ] && [ -n "$(get b serial)" ]; then
  python3 -I "$PNORMPY" waits "$(get a serial)" "$WORK/a/waits"
  python3 -I "$PNORMPY" waits "$(get b serial)" "$WORK/b/waits"
  wres=$(awk 'NR == FNR { ref[$1] = $2; next }
              { seen[$1] = 1
                if (!($1 in ref)) { printf "info %s b %d ms (not in a)\n", $1, $2; next }
                bad = ($2 > ref[$1] + 2000) || ($2 >= 27000)
                printf "%s %s a %d ms b %d ms\n", bad ? "BAD" : "ok", $1, ref[$1], $2 }
              END { for (k in ref) if (!(k in seen)) printf "info %s a %d ms (not in b)\n", k, ref[k] }' \
              "$WORK/a/waits" "$WORK/b/waits" | LC_ALL=C sort -k2)
  if [ -z "$wres" ]; then
    say "no wait values in either run"
    summ "latency" "n/a"
  else
    printf '%s\n' "$wres" | sed 's/^/    /' >> "$REPORT"
    nb=$(printf '%s\n' "$wres" | grep -c '^BAD' || true)
    nk=$(printf '%s\n' "$wres" | grep -c '^ok\|^BAD' || true)
    if [ "$nb" = 0 ]; then summ "latency" "WITHIN BOUND ($nk values)"
    else summ "latency" "OUT OF BOUND ($nb of $nk values)"; ndiff=$((ndiff + 1)); fi
  fi
else
  say "skipped"
  summ "latency" "skipped"
fi
[ -z "$UAPPLIED" ] || { say ""; say "userspace allow-list ($UALLOW, run name $NAME) applied:$UAPPLIED"; summ "uallow" "applied:$UAPPLIED"; }

# exit code / cli / test_host alone do not make a userspace comparison
if [ ! -f "$WORK/a/stdout" ] && [ ! -f "$WORK/a/abi.results" ] && [ ! -f "$WORK/a/cli.txt" ] &&
   [ ! -f "$WORK/b/stdout" ] && [ ! -f "$WORK/b/abi.results" ] && [ ! -f "$WORK/b/cli.txt" ] &&
   [ ! -f "$WORK/a/sensor-tap.txt" ] && [ ! -f "$WORK/a/tsync-tap.txt" ] &&
   [ ! -f "$WORK/b/sensor-tap.txt" ] && [ ! -f "$WORK/b/tsync-tap.txt" ]; then
  incomplete=1
  say "INCOMPLETE: no userspace output (stdout / abi.results / cli.txt) in either run"
fi

# ---------------------------------------------------------------- 6. device transcript
say ""
say "--- 6. device transcript (tdiff ${MODE#--}$([ "$BATCH" = 1 ] && echo ', N12 batching tolerance (O-2)' || echo ', exact counts'))"
if [ "$NOTR" = 1 ]; then
  say "skipped (--no-transcript)"
  summ "transcript" "skipped"
elif [ -z "$(get a transcript)" ] || [ -z "$(get b transcript)" ]; then
  say "MISSING transcript: a='$(get a transcript)' b='$(get b transcript)'"
  summ "transcript" "MISSING"
  incomplete=1
else
  set +e
  python3 -I "$TOOLS/tdiff.py" "$MODE" ${ALLOW:+--allow "$ALLOW"} --max-lines "$MAXL" \
    $([ "$BATCH" = 1 ] && echo --batch-tolerance) \
    --label-a "a" --label-b "b" "$(get a transcript)" "$(get b transcript)" > "$WORK/tdiff.out" 2>&1
  trc=$?
  set -e
  sed 's/^/    /' "$WORK/tdiff.out" >> "$REPORT"
  # tolerated batching deltas (O-2): listed, never counted
  btol=$(sed -n 's/^count \(.*\): a \([0-9]*\), b \([0-9]*\) - within the batching tolerance \([0-9]*\) (info)$/\1 a \2 \/ b \3/p' "$WORK/tdiff.out" |
         awk 'NR > 1 { printf "; " } { printf "%s", $0 }')
  case $trc in
    0) summ "transcript" "IDENTICAL ($(grep -m1 '^streams:\|^strict:' "$WORK/tdiff.out" || true))" ;;
    1) summ "transcript" "DIFFERENT ($(grep -m1 '^verdict:' "$WORK/tdiff.out" | sed 's/verdict: DIFFERENT (//; s/)$//'); $(grep -m1 '^streams:\|^strict:' "$WORK/tdiff.out" || true))"
       ndiff=$((ndiff + 1)) ;;
    *) summ "transcript" "ERROR (tdiff exit $trc)"; incomplete=1 ;;
  esac
  [ -z "$btol" ] || summ "batching (info)" "$(grep -c 'within the batching tolerance' "$WORK/tdiff.out") tolerated: $btol"
  if [ -n "$OUT" ]; then
    for s in a b; do
      python3 -I "$TOOLS/tnorm.py" "$MODE" "$(get $s transcript)" -o "$WORK/$s/transcript.norm" || true
    done
  fi
fi

# ---------------------------------------------------------------- summary
say ""
say "--- summary${PAIR:+ ($PAIR)}"
for l in "${SUMMARY[@]}"; do say "$l"; done
if [ "$ndiff" != 0 ]; then verdict=FAIL rc=1
elif [ "$incomplete" = 1 ]; then verdict=INCOMPLETE rc=2
else verdict=PASS rc=0
fi
say "verdict: $verdict"

if [ -n "$OUT" ]; then
  mkdir -p "$OUT"
  cp "$REPORT" "$OUT/report.txt"
  for s in a b; do
    mkdir -p "$OUT/$s"
    for f in stdout stdout.raw strace transcript.norm cli.txt cli.txt.raw env.txt abi.results sensor-tap.txt tsync-tap.txt; do [ ! -f "$WORK/$s/$f" ] || cp "$WORK/$s/$f" "$OUT/$s/$f"; done
  done
fi
cat "$REPORT"
exit "$rc"
