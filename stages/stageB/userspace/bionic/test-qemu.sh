#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# test-qemu.sh - boot tests of the bionic root (out/bionic, userspace/bionic/build-root.sh)
# in the stage B QEMU guest, on the stock GKI kernel and on the mainline 6.12.58-stageb kernel.
#
#   userspace/bionic/test-qemu.sh [TEST...]     default: all (in this order)
#
#   stock-s0      stock kernel, no modules, no vivian-ep, standalone payload (out/bionic/payload),
#                 started with stock/boot/run-qemu.sh (Debian QEMU of the base image)
#   stock-a       stock kernel + stock copro modules + vivian-ep (stock/bringup/run-stock.sh
#                 --icount), standalone payload, device waits 100 s (/dev/lq comes up ~80 s)
#   mainline-m0   mainline kernel, no modules, vivian-ep (run-mainline.sh --icount), payload
#   mainline-m0-b the same again (determinism check against mainline-m0)
#   scenario-a    P3 scenario payload, psl.ut.variant=vendor, strace on (out/bionic/payload-scenario
#                 = out/userspace/payload/scenario + bionic/), stock kernel + stock modules
#   scenario-m0   the same on the mainline kernel without modules
#   scenario-a-tc / scenario-a-dl-tc   (not in "all" unless named) a differential pair on the stock
#                 kernel + stock modules + psl_copro_testctl.ko (AP stall control, snapshot of
#                 out/drivers/stock/psl_copro_testctl): variant vendor (bionic + vendor libraries)
#                 and variant dl (glibc + pico-copro), then difftest/native/ut-results.py compare
#                 -> logs/p1-bionic-compare-a.log
# Logs: logs/p1-bionic-<test>.log; work files (initramfs with stock files) out/bionic/work/<test>/;
# scenario results extracted with difftest/native/ut-results.py into out/bionic/runs/<test>/.
# Summary: logs/p1-bionic-qemu-summary.log. Exit status 0 if every requested test passed.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../env.sh
source "$HERE/../../env.sh"

BO=$OUT_DIR/bionic
SUM=$LOG_DIR/p1-bionic-qemu-summary.log
[ -d "$BO/payload/bionic" ] || die "out/bionic/payload missing: run userspace/bionic/build-root.sh"
if [ $# -gt 0 ]; then TESTS=("$@")
else TESTS=(stock-s0 stock-a mainline-m0 mainline-m0-b scenario-a scenario-m0 scenario-a-tc scenario-a-dl-tc); fi

# markers every standalone-payload run must show (vendor libraries loaded through the bionic root)
EXP_STANDALONE=(
  '^smoke: dlopen /vendor/lib64/literpc\.so ok$'
  '^smoke: dlopen /vendor/lib64/lite_queue\.so ok$'
  '^smoke: dlsym lq_get_avail_cnt ok$'
  '^smoke: done$'
  '^-----END PSL BIONIC NATIVE-RC-----$'
)
EXP_SCENARIO=('^-----END PSL UT DRIVER-RC-----$' 'bionic: program native: /system/bin/driver-native-bionic as /payload/bin/driver-native-dl')

# expects REGEX...: EX = the matching --expect options of the bring-up runners (bash 3.2: no mapfile)
EX=()
expects() { local e; EX=(); for e in "$@"; do EX+=(--expect "$e"); done; }

# check LOG REGEX...: extra checks for the stock-s0 run (stock/boot/run-qemu.sh has no verdict)
check_log() {
  local logf=$1 ok=1 re n; shift
  grep -aq '^psl-init: done' "$logf" || { echo "  missing: psl-init: done"; ok=0; }
  n=$(grep -ac 'Kernel panic' "$logf" || true); [ "$n" = 0 ] || { echo "  Kernel panic lines: $n"; ok=0; }
  for re in "$@"; do grep -aEq -- "$re" "$logf" || { echo "  expect MISSING: $re"; ok=0; }; done
  [ "$ok" = 1 ]
}

summarise() {   # TEST LOG RC
  local t=$1 logf=$2 rc=$3
  {
    echo "=== $t rc=$rc log=${logf#"$STAGEB_DIR"/}"
    grep -a -E '^\[run-qemu\] (exit|kernel)|^\[bringup\] (exit|init|verdict|expect MISSING)|^# (kernel|qemu|initramfs):' "$logf" || true
    grep -a -E '^psl-init: (start|modules|payload rc|done)' "$logf" || true
    grep -a -E '^(smoke: (start|property|node|literpc_connect|lq_open|lq_getinfo|done)|step1 |rc=|kernel=|stack=|root_kib=|bionic payload: test .* exit)' "$logf" || true
    grep -a -E 'bionic: logcat: .*(ERROR|INFO)|lq_get_mgr|lq_open :|CANNOT LINK|linker: ' "$logf" | sort | uniq -c | head -n 20 || true
    grep -a -E 'bionic: prop: ' "$logf" | sort | uniq -c || true
  } >> "$SUM"
}

# a_list_testctl WORK: run-stock.sh's default stock module list + psl_copro_testctl.ko -> WORK/modules-a.list
# (same construction as difftest/native/run-native.sh --config a)
a_list_testctl() {
  local w=$1 tc=$OUT_DIR/drivers/stock/psl_copro_testctl/psl_copro_testctl.ko
  [ -f "$tc" ] || die "$tc missing (drivers/build.sh stock psl_copro_testctl)"
  bash "$STAGEB_DIR/stock/bringup/run-stock.sh" --dry-run --icount --payload none --log "p1-bionic-modlist-$$" \
    --workdir "$w/modlist" > /dev/null 2>&1 || die "run-stock.sh --dry-run failed"
  rm -f "$LOG_DIR/p1-bionic-modlist-$$.log"
  cp "$w/modlist/modules.list" "$w/modules-a.list"
  rm -rf "$w/modlist"
  cp "$tc" "$w/psl_copro_testctl.ko"
  echo "/stageb/${w#"$STAGEB_DIR"/}/psl_copro_testctl.ko" >> "$w/modules-a.list"
}

ensure_base_image
: > "$SUM.tmp"
echo "# p1-bionic QEMU tests $(date -u +%FT%TZ); root $(sha256sum "$BO/root.cpio" 2>/dev/null | cut -c1-16) ($(du -sk "$BO/root" | cut -f1) KiB)" > "$SUM"
rm -f "$SUM.tmp"
fails=0
for t in "${TESTS[@]}"; do
  logn=p1-bionic-$t
  logf=$LOG_DIR/$logn.log
  work=$BO/work/$t
  rm -rf "$work"; mkdir -p "$work"
  log "test $t -> logs/$logn.log"
  set +e
  case "$t" in
    stock-s0)
      bash "$STAGEB_DIR/initramfs/build-initramfs.sh" -o "$work/initramfs.cpio.gz" -p "$BO/payload" 2> "$work/initramfs.log"
      rc=$?
      if [ "$rc" = 0 ]; then
        bash "$STAGEB_DIR/stock/boot/run-qemu.sh" -i "$work/initramfs.cpio.gz" -l "$logf" -t 600 \
          -a "psl.bionic.wait=5 psl.bionic.tests=smoke,native,orig norandmaps"
        rc=$?
        { echo "[bionic] initramfs: $(tail -n1 "$work/initramfs.log")"; } >> "$logf"
        if [ "$rc" = 0 ]; then check_log "$logf" "${EXP_STANDALONE[@]}" >> "$logf"; rc=$?; fi
        echo "[bionic] verdict=$([ "$rc" = 0 ] && echo PASS || echo FAIL)" >> "$logf"
      fi ;;
    stock-a)
      expects "${EXP_STANDALONE[@]}"
      bash "$STAGEB_DIR/stock/bringup/run-stock.sh" --icount --log "$logn" --workdir "$work" --payload "$BO/payload" \
        --timeout 900 --append "psl.bionic.wait=100 psl.bionic.tests=smoke,native,orig" "${EX[@]}"
      rc=$? ;;
    mainline-m0|mainline-m0-b)
      expects "${EXP_STANDALONE[@]}"
      bash "$STAGEB_DIR/stock/bringup/run-mainline.sh" --icount --modules none --log "$logn" --workdir "$work" \
        --payload "$BO/payload" --timeout 600 --append "psl.bionic.wait=5 psl.bionic.tests=smoke,native,orig" "${EX[@]}"
      rc=$? ;;
    scenario-a|scenario-m0)
      [ -f "$BO/payload-scenario/run.sh" ] || die "out/bionic/payload-scenario missing (userspace/build.sh, then build-root.sh)"
      expects "${EXP_SCENARIO[@]}"
      if [ "$t" = scenario-a ]; then
        bash "$STAGEB_DIR/stock/bringup/run-stock.sh" --icount --log "$logn" --workdir "$work" --payload "$BO/payload-scenario" \
          --timeout 900 --append "psl.ut.variant=vendor psl.ut.strace=1 psl.ut.wait=100" "${EX[@]}"
      else
        bash "$STAGEB_DIR/stock/bringup/run-mainline.sh" --icount --modules none --log "$logn" --workdir "$work" \
          --payload "$BO/payload-scenario" --timeout 600 --append "psl.ut.variant=vendor psl.ut.strace=1 psl.ut.wait=5" "${EX[@]}"
      fi
      rc=$?
      if [ -f "$logf" ]; then
        python3 -I "$STAGEB_DIR/difftest/native/ut-results.py" extract "$logf" "$BO/runs/$t" > "$work/extract.log" 2>&1 ||
          log "WARNING: ut-results.py extract reported problems (see $work/extract.log)"
      fi ;;
    scenario-a-tc|scenario-a-dl-tc)
      a_list_testctl "$work"
      v=vendor; [ "$t" = scenario-a-dl-tc ] && v=dl
      if [ "$v" = vendor ]; then expects "${EXP_SCENARIO[@]}"; else expects '^-----END PSL UT DRIVER-RC-----$'; fi
      bash "$STAGEB_DIR/stock/bringup/run-stock.sh" --icount --log "$logn" --workdir "$work" --payload "$BO/payload-scenario" \
        --modules "$work/modules-a.list" --timeout 900 \
        --append "psl.ut.variant=$v psl.ut.strace=1 psl.ut.wait=100" "${EX[@]}"
      rc=$?
      if [ -f "$logf" ]; then
        python3 -I "$STAGEB_DIR/difftest/native/ut-results.py" extract "$logf" "$BO/runs/$t" > "$work/extract.log" 2>&1 ||
          log "WARNING: ut-results.py extract reported problems (see $work/extract.log)"
      fi ;;
    *) die "unknown test $t" ;;
  esac
  set -e
  summarise "$t" "$logf" "$rc"
  [ "$rc" = 0 ] || fails=$((fails + 1))
  log "test $t rc=$rc"
done

# determinism: the two mainline-m0 runs (serial console without the runner's header/trailer)
if [ -f "$LOG_DIR/p1-bionic-mainline-m0.log" ] && [ -f "$LOG_DIR/p1-bionic-mainline-m0-b.log" ]; then
  if diff <(grep -av -e '^# ' -e '^\[bringup\]' "$LOG_DIR/p1-bionic-mainline-m0.log") \
          <(grep -av -e '^# ' -e '^\[bringup\]' "$LOG_DIR/p1-bionic-mainline-m0-b.log") > "$BO/work/m0-diff.txt"; then
    echo "=== determinism: mainline-m0 and mainline-m0-b serial logs identical" >> "$SUM"
  else
    echo "=== determinism: mainline-m0 vs -b differ in $(grep -c '^[<>]' "$BO/work/m0-diff.txt") lines (out/bionic/work/m0-diff.txt)" >> "$SUM"
  fi
fi
# vendor libraries vs pico-copro on the same configuration (P3 criterion: driver.out, strace.norm)
if [ -d "$BO/runs/scenario-a-tc" ] && [ -d "$BO/runs/scenario-a-dl-tc" ]; then
  {
    echo "# p1-bionic: ut-results.py compare out/bionic/runs/scenario-a-tc (vendor, bionic) out/bionic/runs/scenario-a-dl-tc (pico-copro, glibc dl)"
    echo "# $(date -u +%FT%TZ); qemu: $(grep -a -m1 '^# qemu:' "$LOG_DIR/p1-bionic-scenario-a-tc.log" | cut -c1-140)"
    set +e
    python3 -I "$STAGEB_DIR/difftest/native/ut-results.py" compare "$BO/runs/scenario-a-tc" "$BO/runs/scenario-a-dl-tc"
    echo "compare exit status $?"
    for r in scenario-a-tc scenario-a-dl-tc; do
      echo "$r: $(cat "$BO/runs/$r/driver.rc" 2>/dev/null); vs copro-sim vendor.out: $(tail -n1 "$BO/runs/$r/diff-vs-copro-sim.txt" 2>/dev/null)"
    done
    # informational: the same comparison with the libc-level details masked (openat flags such as
    # O_CLOEXEC / opendir's O_NONBLOCK, read() buffer sizes on sysfs attributes)
    m() { sed -E -e 's/^(openat\("[^"]*", )(0x[0-9a-f]+|0)\)/\1<flags>)/' \
                 -e 's/^(read\(<\/sys\/[^>]*>, "[^"]*", )[0-9]+\)/\1<bufsize>)/' "$1"; }
    echo "== strace.norm with openat flags and sysfs read sizes masked (diff vendor dl):"
    diff <(m "$BO/runs/scenario-a-tc/strace.norm") <(m "$BO/runs/scenario-a-dl-tc/strace.norm")
    echo "masked diff exit status $?"
    echo "== openat flags per path (vendor | pico-copro):"
    paste -d'|' <(grep -o '^openat("[^"]*", [^)]*)' "$BO/runs/scenario-a-tc/strace.norm" | sed -E 's/literpc[0-9]+/literpcN/g' | sort | uniq -c) \
                <(grep -o '^openat("[^"]*", [^)]*)' "$BO/runs/scenario-a-dl-tc/strace.norm" | sed -E 's/literpc[0-9]+/literpcN/g' | sort | uniq -c)
    set -e
  } > "$LOG_DIR/p1-bionic-compare-a.log" 2>&1
  echo "=== vendor vs pico-copro (stock kernel + stock modules + testctl): $(grep -E '^(driver.out|strace.norm) ' "$LOG_DIR/p1-bionic-compare-a.log" | tr -s ' ' | tr '\n' ';') see logs/p1-bionic-compare-a.log" >> "$SUM"
fi
echo "=== failed tests: $fails" >> "$SUM"
cat "$SUM" >&2
[ "$fails" = 0 ]
