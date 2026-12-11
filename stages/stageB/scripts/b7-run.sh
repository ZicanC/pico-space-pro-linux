#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# b7-run.sh - stage B7 (Vivian boot over PCIe, software part): build, run and check everything
# of the stage in one place. docs/b7-impl.md describes what each step proves.
#
#   scripts/b7-run.sh [STEP...]      default: all
#
# STEP  host        container parser + image generator: unit tests and mutation fuzzing, gcc
#                   with ASan/UBSan and clang (drivers/psl_vivian_boot/test/run-host-tests.sh)
#       model       the QEMU volume must have the boot stage (property boot-stage) and match
#                   qemu/MODEL_VERSION; nothing is built here (qemu/build-qemu.sh does that)
#       build       BOOT=1 HDMA=1 drivers/build.sh psl_dw_edma: mainline, mainline debug, stock
#                   (the three HDMA modules + psl_vivian_boot; no other list or module changes)
#       checkpatch  checkpatch.pl --strict on the driver sources
#       svcunit     qemu/test/svc-unit/run.sh (model unit tests incl. the boot stage)
#       qtest       qemu/test/qtest-vivian-boot.py (fake boot endpoint, AP played by the test)
#       e2e         drivers/test/b7/run-boot.sh: configurations b and c, twice each
#       debug       ... configuration bd (debug kernel)
#       manual      ... configuration bm (autoboot=0, slot b, explicit trigger)
#       faults      ... configuration bf (second boot with requests the driver must refuse)
#       compare     ... comparison of the runs (b vs c, repetitions, bd)
#       all         every step above in this order
#
# Environment: QEMU_VOLUME (psl-stageb-qemu), B7_FUZZ (fuzz iterations, default 300000)
# Logs: logs/b7-host-unit.log, b7-drv-build-{mainline,mainline-debug,stock}.log,
#       b7-checkpatch.log, b7-svcunit.log, b7-qtest-boot.log, b7-<cfg>-cli[-debug][-rep2].log
#       (cfg = b, c, bd, bm, bf),
#       b7-e2e-compare.log, b7-summary.log (one line per step). Results: out/b7/.
# Exit: 0 = every selected step passed.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../env.sh
source "$HERE/../env.sh"
set +e
S=$STAGEB_DIR
VOL=${QEMU_VOLUME:-psl-stageb-qemu}
export QEMU_VOLUME=$VOL
SUM=$LOG_DIR/b7-summary.log
ALL=(host model build checkpatch svcunit qtest e2e debug manual faults compare)

step_host() {
  bash "$S/drivers/psl_vivian_boot/test/run-host-tests.sh" "${B7_FUZZ:-300000}" > /dev/null 2>&1
  local rc=$?
  DETAIL=$(grep -a -E '^(test-part-info|b7-host-unit):' "$LOG_DIR/b7-host-unit.log" | tr '\n' ' ')
  return $rc
}

step_model() {
  local out
  out=$(drun -v "$VOL:/qemu-build:ro" -- /qemu-build/install/bin/qemu-system-aarch64 -device vivian-ep,help 2>&1 | grep -c -E '^ +(boot-stage|bl-script|bl-manifest)=')
  [ "$out" = 3 ] || { DETAIL="QEMU in volume $VOL has no boot stage (qemu/build-qemu.sh)"; return 1; }
  out=$(bash "$S/qemu/test/p3/model-version.sh" --check 2>&1); local rc=$?
  DETAIL=$(echo "$out" | tail -n 1)
  return $rc
}

step_build() {
  local t rc=0 try
  DETAIL=""
  for t in mainline mainline-debug stock; do
    for try in 1 2; do   # one retry: virtiofs mtimes occasionally give 'Clock skew detected'
      case "$t" in
        mainline)       BOOT=1 HDMA=1 DRV_LOG=$LOG_DIR/b7-drv-build-$t.log bash "$S/drivers/build.sh" mainline psl_dw_edma ;;
        mainline-debug) BOOT=1 HDMA=1 DEBUG=1 DRV_LOG=$LOG_DIR/b7-drv-build-$t.log bash "$S/drivers/build.sh" mainline psl_dw_edma ;;
        stock)          BOOT=1 HDMA=1 DRV_LOG=$LOG_DIR/b7-drv-build-$t.log bash "$S/drivers/build.sh" stock psl_dw_edma ;;
      esac > /dev/null 2>&1
      local r=$?
      [ $r = 0 ] && break
      grep -q 'Clock skew' "$LOG_DIR/b7-drv-build-$t.log" || break
    done
    [ "$r" = 0 ] || rc=1
    DETAIL+="$t: $(grep -a 'DRIVERS-BUILD:' "$LOG_DIR/b7-drv-build-$t.log" | tail -n 1 | sed 's/DRIVERS-BUILD: //'); "
  done
  return $rc
}

step_checkpatch() {
  local log=$LOG_DIR/b7-checkpatch.log
  docker run --rm --platform "$DOCKER_PLATFORM" -v psl-stageb-kbuild:/kbuild:ro -v "$S:/stageb:ro" "$BASE_IMAGE" bash -c '
    cd /stageb/drivers
    for f in psl_vivian_boot/psl_boot_core.c psl_vivian_boot/psl_part_info.c psl_vivian_boot/psl_part_info.h psl_vivian_boot/Kbuild; do
      echo "=== $f"
      perl /kbuild/linux-6.12.58/scripts/checkpatch.pl --strict --no-tree --terse -f "$f" 2>/dev/null
    done' > "$log" 2>&1
  DETAIL="$(grep -c '^=== ' "$log") files, $(grep -c -E ': (ERROR|WARNING|CHECK):' "$log") findings"
  ! grep -q -E ': (ERROR|WARNING|CHECK):' "$log"
}

step_svcunit() {
  SVCU_LOG=logs/b7-svcunit.log bash "$S/qemu/test/svc-unit/run.sh" > /dev/null 2>&1
  local rc=$?
  DETAIL=$(grep -a '^svc-unit: [0-9]' "$LOG_DIR/b7-svcunit.log" | tail -n 1)
  return $rc
}

step_qtest() {
  (cd "$S" && python3 qemu/test/qtest-vivian-boot.py) > "$LOG_DIR/b7-qtest-boot.log" 2>&1
  local rc=$?
  echo "rc=$rc" >> "$LOG_DIR/b7-qtest-boot.log"
  DETAIL=$(grep -a 'checks passed' "$LOG_DIR/b7-qtest-boot.log" | tail -n 1)
  return $rc
}

e2e() {   # cfg rep
  REP=$2 bash "$S/drivers/test/b7/run-boot.sh" "$1" > /dev/null 2>&1
  local rc=$? d=$OUT_DIR/b7/$1/cli
  [ "$2" = 1 ] || d=$d/rerun
  DETAIL+="$1 rep$2: $(grep -a '^b7-check' "$d/b7-check.txt" 2>/dev/null | sed 's/^b7-check [^:]*: //' || echo 'no result'); "
  return $rc
}
step_e2e() { local rc=0 c r; DETAIL=""; for c in b c; do for r in 1 2; do e2e "$c" "$r" || rc=1; done; done; return $rc; }
step_debug() { DETAIL=""; e2e bd 1; }
step_manual() { DETAIL=""; e2e bm 1; }
step_faults() { DETAIL=""; e2e bf 1; }
step_compare() {
  bash "$S/drivers/test/b7/run-boot.sh" compare > /dev/null 2>&1
  local rc=$?
  DETAIL="$(grep -c 'IDENTICAL' "$LOG_DIR/b7-e2e-compare.log") identical, $(grep -c 'DIFFERENT\|MISSING' "$LOG_DIR/b7-e2e-compare.log") different; $(tail -n 1 "$LOG_DIR/b7-e2e-compare.log")"
  return $rc
}

steps=("$@")
[ ${#steps[@]} -gt 0 ] || steps=(all)
sel=()
for s in "${steps[@]}"; do
  case "$s" in
    all) sel+=("${ALL[@]}") ;;
    -h|--help) sed -n '3,/^set -uo/{/^set -uo/!p;}' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) printf '%s\n' "${ALL[@]}" | grep -qx -- "$s" || { echo "b7-run.sh: unknown step $s (--help)" >&2; exit 2; }
       sel+=("$s") ;;
  esac
done
mkdir -p "$OUT_DIR/b7"
echo "# scripts/b7-run.sh ${steps[*]}  $(date -u +%FT%TZ)  volume $VOL" > "$SUM"
fail=0
for s in "${sel[@]}"; do
  DETAIL=""
  t0=$(date +%s)
  log "b7: step $s"
  "step_$s"; rc=$?
  st=PASS; [ $rc = 0 ] || { st=FAIL; fail=1; }
  printf '%-10s %s  %4ss  %s\n' "$s" "$st" "$(( $(date +%s) - t0 ))" "$DETAIL" | tee -a "$SUM" >&2
done
echo "overall: $([ $fail = 0 ] && echo PASS || echo FAIL)" | tee -a "$SUM" >&2
exit $fail
