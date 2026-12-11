#!/usr/bin/env bash
# Determinism of the vivian-ep transcript: boots the smoke-test initramfs several times per
# configuration and compares the transcripts (with and without the " @<ns>" virtual-time
# suffix of every line).
#
#   determinism-test.sh [config...]
#
#   t-smp1      mainline test kernel, -icount shift=0,sleep=off, -smp 1
#   t-smp2      mainline test kernel, -icount, -smp 2 (icount forces round-robin single-thread TCG)
#   s-smp1      stock GKI Image, -icount, -smp 1
#   s-smp2      stock GKI Image, -icount, -smp 2
#   t-noicount  mainline test kernel, no -icount (MTTCG, virtual clock follows the host), -smp 2
#   s-noicount  stock GKI Image, no -icount, -smp 2
#   t-rr        mainline test kernel, -icount record/replay, -smp 1 (QEMU refuses record/replay
#               with more than one vCPU): run 1 records, the other runs replay the recording
#   s-rr        stock GKI Image, record/replay as t-rr
#
# Verdicts: *-smp1 and *-rr must be bit-identical across runs (timestamps included); *-smp2
# and *-noicount are reported only. Every configuration must give the same transcript once the
# timestamps are removed (same accesses, same order, same values).
#
# Every configuration uses -seed 42 (guest RNG, KASLR seed in the DT) and a VM-clock RTC with
# a fixed base. DET_RUNS=N boots per configuration (default 3), DET_PARALLEL=N boots at a time
# (default 2; host load differs between runs on purpose). Per-run transcripts are kept in
# test/out/det/; the result table goes to logs/qemu-build-icount-determinism.log (DET_LOG=path).
# Exit status 1 if an icount configuration is not bit-identical across its runs.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../env.sh
source "$HERE/../../env.sh"

QEMU_DIR="$HERE/.."
OUT="${DET_LOG:-$LOG_DIR/qemu-build-icount-determinism.log}"
DET="$HERE/out/det"
RUNS="${DET_RUNS:-3}"
PAR="${DET_PARALLEL:-2}"

[ $# -gt 0 ] || set -- t-smp1 t-smp2 s-smp1 s-smp2 t-noicount s-noicount t-rr s-rr

# one_run CONFIG N   (writes $DET/CONFIG-N.{transcript,serial,rc})
one_run() {
  local cfg="$1" n="$2" kernel smp mode icount=() rc=0
  case "$cfg" in
    t-*) kernel=/stagea/test-kernel/Image ;;
    s-*) kernel=/fw/boot/boot/kernel ;;
  esac
  case "$cfg" in
    *-smp1) smp=1; icount=(-icount shift=0,sleep=off) ;;
    *-smp2) smp=2; icount=(-icount shift=0,sleep=off) ;;
    *-noicount) smp=2 ;;
    *-rr) smp=1
          if [ "$n" = 1 ]; then mode=record; else mode=replay; fi
          icount=(-icount "shift=0,sleep=off,rr=$mode,rrfile=/stageb/qemu/test/out/det/$cfg.rr") ;;
  esac
  rm -f "$DET/$cfg-$n".*
  QEMU_TIMEOUT="${DET_TIMEOUT:-300}" QEMU_CONTAINER_NAME="psl-stageb-qemu-det-$$-$cfg-$n" \
  "$QEMU_DIR/run-qemu.sh" \
      -M virt,gic-version=3 -cpu max -smp "$smp" -m 2G \
      -display none -nodefaults -no-reboot -serial stdio \
      ${icount[@]+"${icount[@]}"} -seed 42 -rtc base=2026-01-01T00:00:00,clock=vm \
      -kernel "$kernel" -initrd /stageb/qemu/test/out/initramfs.cpio \
      -append "console=ttyAMA0 rdinit=/init panic=-1" \
      -device "vivian-ep,transcript-vtime=on,transcript=/stageb/qemu/test/out/det/$cfg-$n.transcript" \
      < /dev/null > "$DET/$cfg-$n.serial" 2>&1 || rc=$?
  echo "$rc" > "$DET/$cfg-$n.rc"
}

sha() { if [ -f "$1" ]; then shasum -a 256 "$1" | cut -c1-12; else echo missing; fi; }

"$HERE/build-initramfs.sh"
mkdir -p "$DET"
: > "$OUT"
{
  echo "# determinism test $(date -u +%Y-%m-%dT%H:%M:%SZ): $RUNS runs per config, $PAR in parallel"
  echo "# sha = sha256 of the transcript, sha-no-ts = same with the ' @<ns>' suffixes removed"
} | tee -a "$OUT"

# run all boots, at most $PAR at a time; record/replay runs in order (record first)
jobs_list=() rr_list=()
for cfg in "$@"; do
  case "$cfg" in
    t-smp1|t-smp2|s-smp1|s-smp2|t-noicount|s-noicount)
      for n in $(seq 1 "$RUNS"); do jobs_list+=("$cfg $n"); done ;;
    t-rr|s-rr)
      for n in $(seq 1 "$RUNS"); do rr_list+=("$cfg $n"); done ;;
    *) die "未知配置: $cfg" ;;
  esac
done
t0=$SECONDS
# batches of $PAR (macOS ships bash 3.2: no "wait -n")
running=0
for j in ${jobs_list[@]+"${jobs_list[@]}"}; do
  # shellcheck disable=SC2086
  one_run $j &
  running=$((running + 1))
  if [ "$running" -ge "$PAR" ]; then wait || true; running=0; fi
done
wait || true
for j in ${rr_list[@]+"${rr_list[@]}"}; do
  # shellcheck disable=SC2086
  one_run $j
done
echo "# all boots finished after $((SECONDS - t0)) s" | tee -a "$OUT"

FAILED=0
for cfg in "$@"; do
  shas="" nots=""
  for n in $(seq 1 "$RUNS"); do
    tr="$DET/$cfg-$n.transcript"
    rc="$(cat "$DET/$cfg-$n.rc" 2>/dev/null || echo none)"
    done_ok=no; grep -q 'SMOKE: done' "$DET/$cfg-$n.serial" && done_ok=yes
    lines="$(grep -vc '^#' "$tr" 2>/dev/null)" || true
    lines="${lines:-0}"
    s="$(sha "$tr")"
    if [ -f "$tr" ]; then sed 's/ @[0-9]*$//' "$tr" > "$tr.nots"; fi
    ns="$(sha "$tr.nots")"; rm -f "$tr.nots"
    echo "$cfg-$n rc=$rc guest-done=$done_ok lines=$lines sha=$s sha-no-ts=$ns" | tee -a "$OUT"
    shas="$shas $s"; nots="$nots $ns"
    [ "$rc" = 0 ] && [ "$done_ok" = yes ] || FAILED=1
  done
  n_sha="$(tr ' ' '\n' <<<"$shas" | sed '/^$/d' | sort -u | wc -l | tr -d ' ')"
  n_nots="$(tr ' ' '\n' <<<"$nots" | sed '/^$/d' | sort -u | wc -l | tr -d ' ')"
  case "$cfg" in
    *-smp1|*-rr)
       if [ "$n_sha" = 1 ]; then verdict="PASS bit-identical incl. timestamps"
       else verdict="FAIL $n_sha distinct transcripts"; FAILED=1; fi ;;
    *) verdict="(info: $n_sha distinct with timestamps, $n_nots distinct without)" ;;
  esac
  echo "== $cfg: $verdict" | tee -a "$OUT"
  # where does the first run that differs from run 1 diverge (serial console, kernel printk time)?
  if [ "$n_sha" != 1 ]; then
    for n in $(seq 2 "$RUNS"); do
      if ! cmp -s "$DET/$cfg-1.transcript" "$DET/$cfg-$n.transcript"; then
        d="$(diff <(tr -d '\r' < "$DET/$cfg-1.serial") <(tr -d '\r' < "$DET/$cfg-$n.serial"))" || true
        first="$(grep -m1 '^<' <<<"$d")  $(grep -m1 '^>' <<<"$d")" || true
        [ "$first" != "  " ] || first=""
        echo "   first serial difference run 1 vs run $n: ${first:-none (transcript timestamps only)}" | tee -a "$OUT"
        break
      fi
    done
  fi
  if [ -f "$DET/$cfg.rr" ]; then
    echo "   record/replay log: $(wc -c < "$DET/$cfg.rr" | tr -d ' ') bytes" | tee -a "$OUT"
    rm -f "$DET/$cfg.rr"
  fi
done
# same kernel => same access sequence, whatever the timing mode
nots_shas() { # kernel-prefix config...: sha of every transcript without timestamps
  local k="$1" c n f; shift
  for c in "$@"; do
    [ "${c%%-*}" = "$k" ] || continue
    for n in $(seq 1 "$RUNS"); do
      f="$DET/$c-$n.transcript"
      if [ -f "$f" ]; then sed 's/ @[0-9]*$//' "$f" | shasum -a 256 | cut -c1-12; fi
    done
  done
}
for k in t s; do
  u="$(nots_shas "$k" "$@" | sort -u)"
  [ -n "$u" ] || continue
  if [ "$(wc -l <<<"$u" | tr -d ' ')" = 1 ]; then
    echo "== kernel $k: PASS all configurations give the same transcript without timestamps ($u)" | tee -a "$OUT"
  else
    echo "== kernel $k: FAIL transcripts without timestamps differ between configurations: $(echo $u)" | tee -a "$OUT"; FAILED=1
  fi
done
if [ "$FAILED" = 0 ]; then echo "DETERMINISM RESULT: PASS" | tee -a "$OUT"
else echo "DETERMINISM RESULT: FAIL" | tee -a "$OUT"; fi
exit "$FAILED"
