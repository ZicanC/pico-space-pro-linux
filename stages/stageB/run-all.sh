#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# run-all.sh - reproduce stage B (Linux on PICO Space Pro, co-processor stack in emulation) from its
# inputs with ONE command: tool image, pinned QEMU + vivian-ep device model, mainline kernels, ACK
# preparation + stock-kernel stubs, the clean-room drivers for both targets, DTBs, userspace and the
# frozen P3 payload, device-model tests, the P0 stock-boot check, the P3 runs of configurations
# a / b / c and the a-b / a-c / b-c comparison, the stage B8 matrix (sensor path + time sync on
# a / b / c and its comparison), the stage B6 matrix (HDMA: stock copro_hdma against mainline
# dw-edma on a / b / c and its comparison), then a summary table. Owner: finalize.
# README.md §3, §11, §12.
#
#   ./run-all.sh [options]
#
# Options
#   --list               list the steps (default and optional ones) with their last result
#   --only STEP[,STEP]   run only these steps (any step, optional ones included)
#   --from STEP          start at STEP (the default steps before it are not run)
#   --force              ignore run-all's own up-to-date checks (the component scripts keep their
#                        own: kernel/build-kernel.sh, qemu/build-qemu.sh, stock/modbuild/setup-ack.sh
#                        rebuild only when their inputs changed)
#   --rebuild-payload    re-assemble the frozen P3 payload snapshot out/p3/a/payload from the
#                        build outputs (default: verify it against its manifests)
#   --log NAME           console log logs/NAME.log (default final-run-all, or final-run-all-partial
#                        with --only/--from)
#   -h, --help
#
# Steps (default order; each calls the existing component scripts, see --list):
#   image inputs qemu kernel ack drivers dtb userspace payload tests p0 run-a run-b run-c compare
#   b8-build b8-a b8-b b8-c b8-compare b6-build b6-a b6-b b6-c b6-compare summary
#   optional: b-debug faults b8-debug b6-debug
#
# Behaviour
#   * Idempotent: a step whose inputs did not change since its last PASS is skipped ("UP-TO-DATE");
#     build steps compare file times of inputs and outputs, test/run steps an input fingerprint
#     (stamp files in out/run-all/stamps/).
#   * Stops at the first failing step with its log path and the log's last lines.
#   * Logs: console -> logs/final-run-all.log (full runs) or logs/final-run-all-partial.log
#     (--only/--from); one log per step logs/final-<step>.log (a skipped step appends a note to the
#     log of the run that did the work); component logs logs/final-*.log. The B8 steps log to
#     logs/b8-final-*.log (step b8-build -> b8-final-build.log, b8-a -> b8-final-run-a.log, ...);
#     the B6 steps the same way to logs/b6-final-*.log.
#     Component scripts that only write fixed log names of earlier phases (evidence) get those logs
#     restored afterwards; this run's copies are kept as logs/final-*.log.
#   * Results: summary table logs/final-summary.log (PASS/FAIL/UP-TO-DATE per step, log paths, the
#     P3 matrix, determinism, reproduction vs. the previous run dirs), total time, disk usage.
#   * Run directories are those of the component scripts: out/p3/{a,b,c}/<name>/ (+ rerun/);
#     stage B8: out/b8/final/{a,b,c}/<name>/ (+ rerun/), stage B6: out/b6/final/{a,b,c}/<name>/
#     (+ rerun/), nothing below out/p3.
#     Before a configuration is re-run, a content fingerprint of its run dirs is saved
#     (scripts/run-fingerprint.sh) and compared with the new one afterwards.
#
# Prerequisites: macOS or Linux host with bash >= 3.2, python3, docker (psl-stageb-base:1 is built
# from docker/Dockerfile.base when missing; Docker VM >= 4 CPUs / 6 GiB), ~15 GiB free disk, the
# stock firmware extraction (env.sh: PSL_BOOT_DIR, PSL_FS_DIR, PSL_APEX_DIR), the stage A kernel
# tarball (PSL_KERNEL_TARBALL) and the cached QEMU / ACK tarballs in cache/ (or network access).
set -uo pipefail
S="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=env.sh
source "$S/env.sh"
# 整个阶段 B 的 Docker 复现流程（M5.8 之前）：默认只打印不用 Docker 的做法；PSL_STAGEB_RUNNER=docker 才运行
case " $* " in *" -h "*|*" --help "*|*" --list "*) ;; *) stageb_docker_gate ;; esac
set +e +o errexit          # env.sh turns on -e; every step here checks its results itself
set -uo pipefail
cd "$S" || exit 2

RA=$OUT_DIR/run-all                 # run-all's own state: stamps, step status, fingerprints
ST=$RA/status
SP=$RA/stamps
mkdir -p "$ST" "$SP" "$RA/fp"
VOL=psl-stageb-qemu
NAMES=(scenario-static scenario-dl scenario-vendor scenario-vendor-sysext abi-common cli
       scenario-static-topo2 abi-disruptive abi-exhaustive)
PAIRS=(a-b a-c b-c)
B8_NAMES=(sensor-abi sensor-timer cli-imu cli-timesync tsync-abi)     # scripts/b8-run.sh
B8=$OUT_DIR/b8/final
B6_NAMES=(xfer conc errors align)                                     # scripts/b6-run.sh
B6_A_ONLY=(stock-pm)                                                  # configuration a only
B6=$OUT_DIR/b6/final
# 2026-12-11: the clean-room drivers (B1-B6, the B8 driver side) and the three-configuration
# differential tests were archived to the branch later/stage-b-c (stages/stageB/) and removed from
# this tree; only the Vivian device model and reference configuration a are kept here. The removed
# steps were: kernel, ack, drivers, run-b, run-c, compare, b8-*, b6-*, b-debug, faults (their step
# functions are further down and no longer reachable; the inputs they need are on the branch).
DEFAULT_STEPS=(image inputs qemu dtb userspace payload tests p0 run-a a-sensor b11-frame b13-eyes
               b12-display b16-dfs summary)
OPTIONAL_STEPS=()     # none left: the optional debug / fault steps are on the branch later/stage-b-c
: "${PSL_APEX_DIR:=/Volumes/psl-casefs/$PSL_FW_VERSION/apex/com.android.runtime}"

desc() {
  case "$1" in
    image)     echo "tool image psl-stageb-base:1 (docker/Dockerfile.base)" ;;
    inputs)    echo "stock firmware extraction, cached tarballs, docker, disk" ;;
    qemu)      echo "pinned QEMU 11.1.4 + vivian-ep overlay (fetch-qemu.sh, build-qemu.sh, MODEL_VERSION check)" ;;
    dtb)       echo "virt DTBs with the copro nodes: smp2, smp1, topology-2 smp1 (make-virt-dtb.sh)" ;;
    userspace) echo "pico-copro copy check, userspace/build.sh, bionic root (build-root.sh)" ;;
    payload)   echo "frozen P3 payload out/p3/a/payload: verify manifests (or rebuild)" ;;
    tests)     echo "device-model qtests x12, svc-unit, tools-selftest (qemu/test/run-all.sh), compare tests" ;;
    p0)        echo "P0: stock GKI + 13 stock modules load and probe on vivian-ep (run-stock.sh)" ;;
    run-a)     echo "config a: stock GKI + stock modules, 9 run names x 2 + determinism (ref-a-run.sh)" ;;
    a-sensor)  echo "config a + stock copro_common/sensor/als: sensor-smoke on vivian-ep x 2 + determinism (b8-sensor-demo.sh)" ;;
    b11-frame) echo "B11 frame tap: emu kernel + virtio-gpu, the guest draws 3 marker bands, the model records them (b11-run-frame.sh)" ;;
    b13-eyes)  echo "B13 eye backend: the same guest run judged three ways - chain, backend disconnected, panels frozen (b13-run-eyes.sh)" ;;
    b16-dfs)   echo "B16 DFS reference decoder: build psl-dfs-decode, the test patterns and the decoder self-test (the record's 13 metadata samples, the full 4160x2176 -> 3552x3840 path, noise, robustness); every value of params/vivian-side.params must name its record section or be marked as an assumption (userspace/dfs/build.sh)" ;;
    b12-display) echo "B12 display path: the AP stand-in node, psl-bddisplay, the LiteRPC display service and the frame gate in one guest run (b12-run-display.sh)" ;;
    summary)   echo "summary table, time, disk" ;;
  esac
}

# ------------------------------------------------------------------------------------ options
ONLY="" FROM="" FORCE=0 REBUILD_PAYLOAD=0 LIST=0 LOGNAME_OPT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --list) LIST=1; shift ;;
    --only) ONLY=$2; shift 2 ;;
    --from) FROM=$2; shift 2 ;;
    --force) FORCE=1; shift ;;
    --rebuild-payload) REBUILD_PAYLOAD=1; shift ;;
    --log) LOGNAME_OPT=$2; shift 2 ;;
    -h|--help) sed -n '3,/^set -uo/{/^set -uo/!p;}' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "run-all.sh: unknown option $1 (--help)" >&2; exit 2 ;;
  esac
done
known() { local s; for s in "${DEFAULT_STEPS[@]}" ${OPTIONAL_STEPS[@]+"${OPTIONAL_STEPS[@]}"}; do [ -n "$s" ] && [ "$s" = "$1" ] && return 0; done; return 1; }

if [ "$LIST" = 1 ]; then
  printf '%-10s %-9s %-34s %s\n' STEP DEFAULT "LAST RESULT" DESCRIPTION
  for s in "${DEFAULT_STEPS[@]}" ${OPTIONAL_STEPS[@]+"${OPTIONAL_STEPS[@]}"}; do
    d=yes; case " ${OPTIONAL_STEPS[*]-} " in *" $s "*) d=no ;; esac
    last=$( [ -f "$ST/$s" ] && awk -F'|' '{print $1" "$2"s "$5}' "$ST/$s" | cut -c1-34 || echo -)
    printf '%-10s %-9s %-34s %s\n' "$s" "$d" "$last" "$(desc "$s")"
  done
  exit 0
fi

STEPS=()
if [ -n "$ONLY" ]; then
  IFS=',' read -r -a STEPS <<< "$ONLY"
else
  started=$([ -z "$FROM" ] && echo 1 || echo 0)
  for s in "${DEFAULT_STEPS[@]}"; do
    [ "$s" = "$FROM" ] && started=1
    [ "$started" = 1 ] || continue
    [ "$s" = summary ] && continue
    STEPS+=("$s")
  done
  [ -z "$FROM" ] || [ ${#STEPS[@]} -gt 0 ] || { echo "run-all.sh: unknown --from step $FROM" >&2; exit 2; }
  STEPS+=(summary)
fi
for s in "${STEPS[@]}"; do known "$s" || { echo "run-all.sh: unknown step '$s' (--list)" >&2; exit 2; }; done

# one run-all at a time (other agents use the component scripts, not this lock)
LOCK=$RA/.lock
if ! mkdir "$LOCK" 2>/dev/null; then
  pid=$(cat "$LOCK/pid" 2>/dev/null)
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then echo "run-all.sh: already running (pid $pid)" >&2; exit 2; fi
  rm -rf "$LOCK"; mkdir "$LOCK"
fi
echo $$ > "$LOCK/pid"
trap 'rm -rf "$LOCK"' EXIT
trap 'echo; echo "run-all.sh: interrupted (containers started by component scripts stop at their own timeouts; list them with: docker ps --filter name=psl-stageb)"; exit 130' INT TERM

if [ -n "$LOGNAME_OPT" ]; then MAINLOG=$LOG_DIR/$LOGNAME_OPT.log
elif [ -n "$ONLY$FROM" ]; then MAINLOG=$LOG_DIR/final-run-all-partial.log; else MAINLOG=$LOG_DIR/final-run-all.log; fi
exec > >(tee "$MAINLOG") 2>&1
T0=$(date +%s)
echo "# run-all.sh $(date -u +%FT%TZ)  steps: ${STEPS[*]}  force=$FORCE rebuild-payload=$REBUILD_PAYLOAD"
echo "# host $(uname -sm), $(docker version --format 'docker {{.Server.Version}}' 2>/dev/null), stageb-qemu $S"

# ------------------------------------------------------------------------------------ helpers
rel() { echo "${1#"$S"/}"; }
detail() { echo "$*" >> "$ST/.detail"; echo "detail: $*"; }
sha16() { shasum -a 256 "$1" | cut -c1-16; }
# stamp_of PATH... : fingerprint of files (directories: every file below, work dirs excluded)
stamp_of() {
  local p
  for p in "$@"; do
    if [ -d "$p" ]; then
      find "$p" -type f ! -path '*/__pycache__/*' ! -path '*/.work/*' ! -name '*.pyc' ! -name '.DS_Store' | LC_ALL=C sort
    elif [ -e "$p" ]; then echo "$p"; else echo "missing:$p"; fi
  done | while read -r f; do
    case "$f" in missing:*) echo "$f" ;; *) echo "$(shasum -a 256 "$f" | cut -c1-64) ${f#"$S"/}" ;; esac
  done | shasum -a 256 | cut -c1-64
}
stamp_ok() {   # step stamp -> 0 when the last PASS of step had this stamp
  [ "$FORCE" = 0 ] && [ -f "$SP/$1" ] && [ "$(cat "$SP/$1")" = "$2" ] && [ -f "$ST/$1" ] &&
    case "$(cut -d'|' -f1 "$ST/$1")" in PASS|UP-TO-DATE) true ;; *) false ;; esac
}
stamp_set() { echo "$2" > "$SP/$1"; }
prev_detail() { cut -d'|' -f5 "$ST/$1" | sed 's/^\(unchanged since last PASS: \)*//'; }
# outdated OUTPUT... -- INPUT... : 0 when an output is missing or an input is newer than an output
outdated() {
  local outs=() o
  while [ $# -gt 0 ] && [ "$1" != -- ]; do outs+=("$1"); shift; done; shift
  [ "$FORCE" = 1 ] && return 0
  for o in "${outs[@]}"; do
    [ -e "$o" ] || { echo "outdated: missing $(rel "$o")"; return 0; }
    if [ -n "$(find "$@" -type f -newer "$o" ! -name README.md ! -path '*/__pycache__/*' ! -path '*/test/*' -print -quit 2>/dev/null)" ]; then
      echo "outdated: inputs newer than $(rel "$o")"; return 0
    fi
  done
  return 1
}
# keep_log NAME... / restore_log NAME... : component scripts that write fixed evidence log names
keep_log() { local n; mkdir -p "$RA/keep"; for n in "$@"; do [ ! -f "$LOG_DIR/$n.log" ] || cp -p "$LOG_DIR/$n.log" "$RA/keep/$n.log"; done; }
restore_log() {   # NEWNAME OLDNAME
  [ ! -f "$LOG_DIR/$2.log" ] || mv -f "$LOG_DIR/$2.log" "$LOG_DIR/$1.log"
  [ ! -f "$RA/keep/$2.log" ] || mv -f "$RA/keep/$2.log" "$LOG_DIR/$2.log"
}
qemu_sha() {
  [ -s "$RA/qemu-binary.sha256" ] || docker run --rm -v "$VOL:/q:ro" "$BASE_IMAGE" sha256sum /q/install/bin/qemu-system-aarch64 2>/dev/null | cut -c1-64 > "$RA/qemu-binary.sha256"
  cat "$RA/qemu-binary.sha256"
}
payload_manifests() { echo "$OUT_DIR"/p3/a/payload.sha256 "$OUT_DIR"/p3/a/payload-{abi-common,abi-lr19,scenario-vendor-sysext}.sha256; }
kos() { find "$@" -name '*.ko' -type f ! -path '*/build/*' 2>/dev/null | LC_ALL=C sort; }
# batch_info LOG : the N12 batching deltas tdiff tolerated (rule O-2) as "key a N / b M; ..."
batch_info() { sed -n 's/^ *count \(.*\): a \([0-9]*\), b \([0-9]*\) - within the batching tolerance [0-9]* (info)$/\1 a \2 \/ b \3/p' "$1" 2>/dev/null |
               awk 'NR > 1 { printf "; " } { printf "%s", $0 }'; }

# steplog STEP : the step's log (B8 steps: logs/b8-final-*.log, b8-a -> b8-final-run-a.log)
steplog() {
  case "$1" in
    b8-[abc]) echo "$LOG_DIR/b8-final-run-${1#b8-}.log" ;;
    b8-*)     echo "$LOG_DIR/b8-final-${1#b8-}.log" ;;
    b6-[abc]) echo "$LOG_DIR/b6-final-run-${1#b6-}.log" ;;
    b6-*)     echo "$LOG_DIR/b6-final-${1#b6-}.log" ;;
    *)        echo "$LOG_DIR/final-$1.log" ;;
  esac
}
# run_step STEP : run step_<STEP> with its output in logs/final-<STEP>.log; stop on failure
FAILED=""
run_step() {
  local s=$1 f=step_${1//-/_} slog t rc st
  slog=$(steplog "$1")
  t=$(date +%s); : > "$ST/.detail"
  printf '\n== %-10s %s\n' "$s" "$(desc "$s")"
  { echo "# run-all.sh step $s $(date -u +%FT%TZ) force=$FORCE"; "$f"; } > "$slog.tmp" 2>&1
  rc=$?
  if [ "$rc" = 10 ] && [ -s "$slog" ]; then   # skipped: keep the log of the run that did the work
    { echo "# $(date -u +%FT%TZ) run-all: UP-TO-DATE, step skipped; output of the check:"; sed 's/^/#   /' "$slog.tmp"; } >> "$slog"
    rm -f "$slog.tmp"
  else
    mv -f "$slog.tmp" "$slog"
  fi
  case "$rc" in 0) st=PASS ;; 10) st=UP-TO-DATE ;; 11) st=INFO ;; *) st=FAIL ;; esac
  local dt=$(( $(date +%s) - t ))
  printf '%s|%s|%s|%s|%s\n' "$st" "$dt" "$(rel "$slog")" "$(date -u +%FT%TZ)" "$(tr '\n' ';' < "$ST/.detail" | sed 's/;$//')" > "$ST/$s"
  sed 's/^/   /' "$ST/.detail"
  printf '   -> %s (%ss)  log: %s\n' "$st" "$dt" "$(rel "$slog")"
  if [ "$st" = FAIL ]; then
    FAILED=$s
    echo "   ---- last lines of $(rel "$slog"):"
    tail -n 25 "$slog" | sed 's/^/   | /'
    return 1
  fi
  return 0
}

# ------------------------------------------------------------------------------------ steps
step_image() {
  if docker image inspect "$BASE_IMAGE" > /dev/null 2>&1 || { sleep 2; docker image inspect "$BASE_IMAGE" > /dev/null 2>&1; }; then
    detail "$BASE_IMAGE present ($(docker image inspect -f '{{.Id}}' "$BASE_IMAGE" | cut -c8-19), $(docker image inspect -f '{{.Created}}' "$BASE_IMAGE" | cut -c1-19))"
    return 10
  fi
  ensure_base_image || return 1
  detail "$BASE_IMAGE built from docker/Dockerfile.base"
}

step_inputs() {
  local bad=0 p
  docker info > /dev/null 2>&1 || { echo "docker not reachable"; bad=1; }
  for p in "$PSL_BOOT_DIR/boot/kernel" \
           "$PSL_FS_DIR/vendor_dlkm/lib/modules/copro_pcie.ko" \
           "$PSL_FS_DIR/system_dlkm/lib/modules/rpmsg_ns.ko" \
           "$PSL_FS_DIR/system_dlkm/lib/modules/virtio_rpmsg_bus.ko" \
           "$PSL_FS_DIR/vendor/lib64/literpc.so" "$PSL_FS_DIR/system_ext/lib64/literpc.so" \
           "$PSL_APEX_DIR/lib64/bionic/libc.so" \
           "$PSL_KERNEL_TARBALL" "$PSL_KERNEL_TARSIGN" \
           "$PSL_WORK/pico-copro/src/literpc.c"; do
    if [ -e "$p" ]; then echo "ok       $p"; else echo "MISSING  $p"; bad=1; fi
  done
  for p in "$CACHE_DIR/qemu/qemu-11.1.4.tar.xz" "$CACHE_DIR/ack/android16-6.12.58_r00.tar.gz"; do
    if [ -e "$p" ]; then echo "ok       $p (cached)"; else echo "absent   $p (will be downloaded)"; fi
  done
  local free_gb
  free_gb=$(df -k "$S" | awk 'NR==2 {printf "%d", $4/1048576}')
  echo "host free disk: ${free_gb} GiB"
  [ "$free_gb" -ge 10 ] || { echo "less than 10 GiB free"; bad=1; }
  detail "stock extraction + tarballs present: $([ $bad = 0 ] && echo yes || echo NO); free ${free_gb} GiB"
  return $bad
}

step_qemu() {
  bash qemu/fetch-qemu.sh || return 1
  QEMU_BUILD_LOG=$LOG_DIR/final-qemu-build.log bash qemu/build-qemu.sh || return 1
  rm -f "$RA/qemu-binary.sha256"
  local out
  out=$(bash qemu/test/p3/model-version.sh --check 2>&1); local rc=$?
  echo "$out"
  [ $rc = 0 ] || { detail "MODEL_VERSION check FAILED: $out"; return 1; }
  qemu_sha > /dev/null
  detail "QEMU $(sed -n 's/^QEMU_VERSION=//p' qemu/VERSION), binary $(cut -c1-16 "$RA/qemu-binary.sha256") = qemu/MODEL_VERSION ($(sed -n 's/^build_id=//p' qemu/MODEL_VERSION))"
}

step_kernel() {
  local v r all=10
  for v in base debug; do
    bash kernel/build-kernel.sh "$v" || return 1
    if grep -q 'UP-TO-DATE' "$LOG_DIR/kernel-build-$v-last-run.log"; then r=up-to-date; else r=built; all=0; fi
    local want have
    want=$(sed -n 's/^image_sha256=//p' "$OUT_DIR/kernel/$v/build-info.txt")
    have=$(shasum -a 256 "$OUT_DIR/kernel/$v/Image" | cut -c1-64)
    [ "$want" = "$have" ] || { detail "$v: Image sha256 differs from build-info"; return 1; }
    detail "$v: $(cat "$OUT_DIR/kernel/$v/kernelrelease") Image ${have:0:16} ($r)"
  done
  return $all
}

step_ack() {
  bash stock/modbuild/setup-ack.sh || return 1
  local stubs=("$OUT_DIR/modbuild/stubs/psl_ipc_logging_stub/psl_ipc_logging_stub.ko"
               "$OUT_DIR/modbuild/stubs/psl_msm_pcie_stub/psl_msm_pcie_stub.ko")
  if outdated "${stubs[@]}" -- stock/stubs stock/modbuild/build-ext-module.sh "$OUT_DIR/modbuild/Module.symvers"; then
    local before after
    before=$(cat "${stubs[@]}" 2>/dev/null | shasum -a 256 | cut -c1-16)
    keep_log p0-modbuild-build-stubs
    bash stock/stubs/build-stubs.sh; local rc=$?
    restore_log final-ack-build-stubs p0-modbuild-build-stubs
    [ $rc = 0 ] || return 1
    after=$(cat "${stubs[@]}" | shasum -a 256 | cut -c1-16)
    detail "ACK tree ready; stubs rebuilt ($([ "$before" = "$after" ] && echo byte-identical to the previous build || echo "new content $after"))"
  else
    detail "ACK tree ready (setup-ack.sh idempotent); stubs up to date"
  fi
}

step_drivers() {
  local outs
  outs=$(kos "$OUT_DIR/drivers/mainline" "$OUT_DIR/drivers/mainline-debug" "$OUT_DIR/drivers/stock")
  local lists=("$OUT_DIR/drivers/mainline/base/modules.list" "$OUT_DIR/drivers/mainline/debug/modules.list" "$OUT_DIR/drivers/stock/modules.list")
  # shellcheck disable=SC2086
  if ! outdated "${lists[@]}" $outs -- drivers kernel/build-ext-module.sh stock/modbuild/build-ext-module.sh \
        "$OUT_DIR/kernel/base/Module.symvers" "$OUT_DIR/kernel/debug/Module.symvers" "$OUT_DIR/modbuild/Module.symvers"; then
    detail "$(echo "$outs" | grep -c .) .ko up to date"
    return 10
  fi
  local before=$RA/drivers-before.sha256 after=$RA/drivers-after.sha256 t
  # shellcheck disable=SC2086
  [ -z "$outs" ] && : > "$before" || shasum -a 256 $outs | sed "s#$S/##" > "$before"
  for t in mainline mainline-debug stock; do
    local try rc=1
    for try in 1 2; do   # one retry: virtiofs mtimes occasionally give 'Clock skew detected' under WERROR
      case "$t" in
        # TSYNC=1: psl_time_sync is built with the set (B8); it never enters modules.list
        mainline) TSYNC=1 DRV_LOG=$LOG_DIR/final-drivers-$t.log bash drivers/build.sh mainline ;;
        mainline-debug) TSYNC=1 DEBUG=1 DRV_LOG=$LOG_DIR/final-drivers-$t.log bash drivers/build.sh mainline ;;
        stock) TSYNC=1 DRV_LOG=$LOG_DIR/final-drivers-$t.log bash drivers/build.sh stock ;;
      esac
      rc=$?
      [ $rc = 0 ] && break
      echo "drivers/build.sh $t failed (try $try)"
      grep -q 'Clock skew' "$LOG_DIR/final-drivers-$t.log" || break
    done
    [ $rc = 0 ] || { detail "drivers/build.sh $t FAILED (logs/final-drivers-$t.log)"; return 1; }
    echo "$t: $(grep -a 'DRIVERS-BUILD:' "$LOG_DIR/final-drivers-$t.log" | tail -1)"
  done
  outs=$(kos "$OUT_DIR/drivers/mainline" "$OUT_DIR/drivers/mainline-debug" "$OUT_DIR/drivers/stock")
  # shellcheck disable=SC2086
  shasum -a 256 $outs | sed "s#$S/##" > "$after"
  local n same
  n=$(grep -c . "$after"); same=$(comm -12 <(sort "$before") <(sort "$after") | grep -c .)
  detail "3 targets built (base, debug, stock): $n .ko, $same byte-identical to the previous build"
  grep -h 'check_ko\|RESULT: OK' "$LOG_DIR/final-drivers-stock.log" | sort | uniq -c | head -3
}

step_dtb() {
  local spec name out args rc=10 chk=$RA/dts-check
  for spec in "out/dts/virt-copro.dtb|-P" "out/dts/virt-copro-smp1.dtb|-P -s 1" \
              "out/bringup/dts/virt-copro-topo2-smp1.dtb|-P -D PSL_PCI_TOPO=2 -s 1 -m 2G"; do
    out=$S/${spec%%|*} args=${spec#*|} name=$(basename "$out")
    if [ ! -f "$out" ]; then
      mkdir -p "$(dirname "$out")"
      # shellcheck disable=SC2086
      bash stock/dts/make-virt-dtb.sh $args -o "$out" || return 1
      detail "$name generated"; rc=0
    elif [ "$FORCE" = 1 ]; then
      mkdir -p "$chk"
      # shellcheck disable=SC2086
      bash stock/dts/make-virt-dtb.sh $args -o "$chk/$name" || return 1
      if cmp -s "$out" "$chk/$name"; then detail "$name regenerated: byte-identical ($(sha16 "$out"))"
      else detail "$name regenerated: DIFFERENT from the one in use ($(sha16 "$out") vs $(sha16 "$chk/$name"))"; return 1; fi
      rc=0
    else
      detail "$name present ($(sha16 "$out"), $(cat "$out.args" 2>/dev/null))"
    fi
  done
  rm -rf "$chk"
  return $rc
}

step_userspace() {
  bash userspace/tools/copy-pico-copro.sh --check || { detail "userspace/pico-copro differs from WORK/pico-copro"; return 1; }
  if ! outdated "$OUT_DIR/userspace/BUILDINFO.txt" "$OUT_DIR/bionic/root/MANIFEST.txt" -- userspace difftest/native; then
    detail "pico-copro copy matches its origin; out/userspace and out/bionic up to date"
    return 10
  fi
  UT_LOG=$LOG_DIR/final-userspace-build.log bash userspace/build.sh || return 1
  bash userspace/bionic/build-root.sh --log "$LOG_DIR/final-bionic-build.log" || return 1
  # reproducibility of the frozen payload's binaries (information)
  local P=$OUT_DIR/p3/a/payload pair same=0 tot=0 diffs=""
  for pair in bin/abi-tests:abi/bin/abi-tests bin/copro-cli:cli/bin/copro-cli bin/test_host:cli/bin/test_host \
              bin/copro-driver:scenario/bin/copro-driver bin/strace:scenario/bin/strace \
              bin/driver-native-static:scenario/bin/driver-native-static bin/driver-native-dl:scenario/bin/driver-native-dl \
              lib/libpicocopro.so:scenario/lib/libpicocopro.so; do
    tot=$((tot + 1))
    if cmp -s "$OUT_DIR/userspace/${pair%%:*}" "$P/${pair#*:}"; then same=$((same + 1)); else diffs+=" ${pair%%:*}"; fi
  done
  tot=$((tot + 1))
  if cmp -s "$OUT_DIR/bionic/build/driver-native-bionic" "$P/scenario-vendor/bionic/system/bin/driver-native-bionic"; then same=$((same + 1)); else diffs+=" driver-native-bionic"; fi
  detail "userspace + bionic root rebuilt; $same/$tot rebuilt binaries byte-identical to the frozen payload${diffs:+ (different:$diffs)}"
}

step_payload() {
  if [ "$REBUILD_PAYLOAD" = 1 ] || [ ! -f "$OUT_DIR/p3/a/payload.sha256" ]; then
    bash scripts/p3-payload.sh rebuild || return 1
    detail "payload snapshot rebuilt: $(grep -a 'booted files' "$LOG_DIR/final-payload.log" | tail -1 | sed 's/.*booted files/booted files/')"
    detail "$(grep -a 'snapshot verified' "$LOG_DIR/final-payload.log" | tail -1)"
    return 0
  fi
  bash scripts/p3-payload.sh check || return 1
  detail "$(bash scripts/p3-payload.sh check | tail -1 | sed 's/^p3-payload: //'), payload.sha256 $(sha16 "$OUT_DIR/p3/a/payload.sha256")"
  return 0
}

step_tests() {
  local st
  st=$(echo "$(qemu_sha) $(stamp_of qemu/test difftest/compare.sh)" | shasum -a 256 | cut -c1-64)
  if stamp_ok tests "$st"; then detail "unchanged since last PASS: $(prev_detail tests)"; return 10; fi
  QEMU_VOLUME=$VOL bash qemu/test/run-all.sh final-qtest 3; local rc=$?
  local sum=$LOG_DIR/final-qtest-summary.log
  local n_ok n_all checks
  n_all=$(grep -cE '^[a-z-]+ +(PASS|FAIL) ' "$sum"); n_ok=$(grep -cE '^[a-z-]+ +PASS ' "$sum")
  checks=$(grep -oE '[0-9]+/[0-9]+ checks passed|# [0-9]+ checks, [0-9]+ failed' "$sum" | awk '{ if ($0 ~ /^#/) {s+=$2} else {split($1,a,"/"); s+=a[1]} } END {print s}')
  detail "qemu/test/run-all.sh: $n_ok/$n_all PASS ($checks checks) -> logs/final-qtest-summary.log"
  [ $rc = 0 ] || return 1
  COMPARE_OUT=$RA/compare-ref-ref bash qemu/test/tools-selftest/run-compare.sh --log final-tools-compare || { detail "run-compare.sh FAILED"; return 1; }
  detail "compare.sh tests (run-compare.sh): $(grep -acE '^# PASS \(exit' "$LOG_DIR/final-tools-compare.log") cases PASS, $(grep -acE '^# FAIL \(exit' "$LOG_DIR/final-tools-compare.log") FAIL, $(grep -ac '^SKIP (' "$LOG_DIR/final-tools-compare.log") SKIP, $(tail -1 "$LOG_DIR/final-tools-compare.log" | sed 's/^# //')"
  rm -rf "$RA/compare-ref-ref"
  stamp_set tests "$st"
}

step_p0() {
  local st w=$RA/p0
  st=$(echo "$(qemu_sha) $(stamp_of "$PSL_BOOT_DIR/boot/kernel" "$OUT_DIR/modbuild/stubs" "$OUT_DIR/dts/virt-copro-smp1.dtb" stock/bringup stock/boot/copro-modules.order initramfs)" | shasum -a 256 | cut -c1-64)
  if stamp_ok p0 "$st"; then detail "unchanged since last PASS: $(prev_detail p0)"; return 10; fi
  rm -rf "$w"; mkdir -p "$w"
  bash stock/bringup/run-stock.sh --icount --log final-p0-stock --workdir "$w" --wait 40 \
    --transcript "$w/p0-stock.transcript" \
    --expect 'psl-init: done: modules ok=13 failed=0' \
    --expect 'copro_pci_probe: copro PCI driver probed successfully' \
    --expect 'lite_ipc_probe.*copro Lite IPC driver probed successfully' \
    --expect 'enabled_vectors=32' \
    --expect 'ipc mem mode handshake successfully'
  local rc=$?
  rm -f "$w/initramfs.cpio.gz"
  local L=$LOG_DIR/final-p0-stock.log
  detail "$(grep -a '^\[bringup\] init:' "$L" | sed 's/^\[bringup\] init: //'); $(grep -ac '^\[bringup\] expect OK' "$L")/5 expects OK; $(grep -a '^\[bringup\] verdict' "$L" | sed 's/^\[bringup\] //') -> logs/final-p0-stock.log"
  [ $rc = 0 ] || return 1
  stamp_set p0 "$st"
}

# fingerprint helpers for the run steps
fp_before() { local c=$1; shift; [ -d "$OUT_DIR/p3/$c" ] && bash scripts/run-fingerprint.sh "$c" "$@" > "$RA/fp/$c-before.txt"; }
fp_after() {
  local c=$1; shift
  bash scripts/run-fingerprint.sh "$c" "$@" > "$RA/fp/$c-after.txt"
  if [ -s "$RA/fp/$c-before.txt" ]; then
    bash scripts/run-fingerprint.sh --compare "$RA/fp/$c-before.txt" "$RA/fp/$c-after.txt" > "$LOG_DIR/final-$c-reproduction.log"
    detail "$(head -1 "$LOG_DIR/final-$c-reproduction.log") -> logs/final-$c-reproduction.log"
  fi
}
run_stamp() {   # cfg -> input fingerprint of a configuration's runs
  case "$1" in
    a) stamp_of $(payload_manifests) "$PSL_BOOT_DIR/boot/kernel" "$OUT_DIR/modbuild/stubs" "$OUT_DIR/dts/virt-copro-smp1.dtb" \
         "$OUT_DIR/bringup/dts/virt-copro-topo2-smp1.dtb" qemu/test/p3/ref-a-run.sh stock/bringup initramfs ;;
    b) stamp_of $(payload_manifests) "$OUT_DIR/kernel/base/Image" $(kos "$OUT_DIR/drivers/mainline") "$OUT_DIR/drivers/mainline/base/modules.list" \
         drivers/test/p3/run-b.sh drivers/test/p3/final-b.sh drivers/test/p3/payloads stock/bringup initramfs "$OUT_DIR/userspace/bin/abi-tests" "$OUT_DIR/userspace/bin/copro-cli" ;;
    c) stamp_of $(payload_manifests) "$PSL_BOOT_DIR/boot/kernel" $(kos "$OUT_DIR/drivers/stock") "$OUT_DIR/drivers/stock/modules.list" \
         "$OUT_DIR/dts/virt-copro-smp1.dtb" "$OUT_DIR/bringup/dts/virt-copro-topo2-smp1.dtb" drivers/test/p3/run-c.sh drivers/test/p3/final-c.sh \
         drivers/test/p3/payloads stock/bringup initramfs "$OUT_DIR/p3/a/scenario-static/run.args" "$OUT_DIR/userspace/bin/abi-tests" "$OUT_DIR/userspace/bin/copro-cli" ;;
  esac
}

step_run_a() {
  local st n r1 r2 bad=0
  st=$(echo "$(qemu_sha) $(run_stamp a)" | shasum -a 256 | cut -c1-64)
  if stamp_ok run-a "$st"; then detail "unchanged since last PASS: $(prev_detail run-a)"; return 10; fi
  fp_before a "${NAMES[@]}"
  for n in "${NAMES[@]}"; do
    LOG_PREFIX=final-a bash qemu/test/p3/ref-a-run.sh "$n" 1 > "$RA/run-a-$n-1.txt" 2>&1 & local p1=$!
    sleep 2
    LOG_PREFIX=final-a bash qemu/test/p3/ref-a-run.sh "$n" 2 > "$RA/run-a-$n-2.txt" 2>&1 & local p2=$!
    wait $p1; r1=$?; wait $p2; r2=$?
    echo "$n: rep1 rc=$r1 rep2 rc=$r2  $(grep -a '^\[bringup\] verdict' "$LOG_DIR/final-a-$n.log" | tail -1)"
    [ $r1 = 0 ] && [ $r2 = 0 ] || { bad=1; cat "$RA/run-a-$n-1.txt" "$RA/run-a-$n-2.txt" | tail -20; }
  done
  rm -f "$RA"/run-a-*.txt
  DET_NAMES="${NAMES[*]}" DET_LOG=$LOG_DIR/final-a-determinism.log bash qemu/test/p3/determinism.sh || bad=1
  local nd
  nd=$(grep -c 'DETERMINISTIC$' "$LOG_DIR/final-a-determinism.log")
  detail "${#NAMES[@]} names x 2 runs: $([ $bad = 0 ] && echo all verdict=PASS || echo FAILURES); $nd/${#NAMES[@]} deterministic -> logs/final-a-determinism.log"
  fp_after a "${NAMES[@]}"
  [ $bad = 0 ] || return 1
  stamp_set run-a "$st"
}

# run_bc CFG : configurations b and c (final-b.sh / final-c.sh)
run_bc() {
  local c=$1 st sum names=("${NAMES[@]}" stack) bad=0 n
  st=$(echo "$(qemu_sha) $(run_stamp "$c")" | shasum -a 256 | cut -c1-64)
  if stamp_ok "run-$c" "$st"; then detail "unchanged since last PASS: $(prev_detail run-$c)"; return 10; fi
  fp_before "$c" "${names[@]}"
  if [ "$c" = b ]; then
    bash drivers/test/p3/final-b.sh --log-prefix final-b --qemu-volume "$VOL" --payload-root out/p3/a/payload "${names[@]}"
    sum=$LOG_DIR/final-b-final.log
  else
    bash drivers/test/p3/final-c.sh --log-prefix final-c --qemu-volume "$VOL" "${names[@]}"
    sum=$LOG_DIR/final-c-final.log
  fi
  local nd npass
  nd=$(grep -cE '^[a-z0-9-]+ +verdict: DETERMINISTIC$' "$sum")
  npass=$(grep -c 'verdict=PASS' "$sum")
  [ "$nd" = "${#names[@]}" ] && [ "$npass" = $((2 * ${#names[@]})) ] || bad=1
  local stk
  stk=$(grep -a 'RESULT pass=' "$OUT_DIR/p3/$c/stack/serial.log" 2>/dev/null | tail -1 | sed 's/.*RESULT //')
  [ -n "$stk" ] && echo "$stk" | grep -q 'fail=0' || bad=1
  detail "${#names[@]} names x 2 runs: $npass/$((2 * ${#names[@]})) verdict=PASS, $nd/${#names[@]} deterministic; stack: ${stk:-missing} -> $(rel "$sum")"
  fp_after "$c" "${names[@]}"
  [ $bad = 0 ] || return 1
  stamp_set "run-$c" "$st"
}
step_run_b() { run_bc b; }
step_run_c() { run_bc c; }

step_compare() {
  local C=$RA/cmp M=$LOG_DIR/final-matrix.log n p x y v sv nv rc fail=0 tr ua bs bt bu nbatch=0
  rm -rf "$C"; mkdir -p "$C"
  {
    echo "# P3 matrix (run-all.sh compare) $(date -u +%FT%TZ)"
    bash qemu/test/p3/model-version.sh --check 2>&1 | sed 's/^/# /'
    echo "# compare.sh $(sha16 difftest/compare.sh)  tnorm $(sha16 qemu/test/tnorm.py)  tdiff $(sha16 qemu/test/tdiff.py)  tdiff-allow $(sha16 qemu/test/tdiff-allow.txt) ($(grep -cvE '^[[:space:]]*(#|$)' qemu/test/tdiff-allow.txt) entries)  userspace-allow $(sha16 difftest/userspace-allow.txt) ($(grep -cvE '^[[:space:]]*(#|$)' difftest/userspace-allow.txt) entries)"
    echo "# N12 rule O-2 (docs/p3-fixes.md section 7): batching counters with tdiff --batch-tolerance (semantic, strict, uncut); tolerated deltas listed as info, never counted"
    printf '%-22s %-5s %-44s %-9s %s\n' NAME PAIR "SEMANTIC (verdict)" STRICT "UNCUT (tdiff --no-cut)"
  } > "$M"
  for n in "${NAMES[@]}"; do
    for p in "${PAIRS[@]}"; do
      x=${p%-*} y=${p#*-}
      local A=$OUT_DIR/p3/$x/$n B=$OUT_DIR/p3/$y/$n L=$LOG_DIR/final-cmp-$p-$n
      if [ ! -d "$A" ] || [ ! -d "$B" ]; then printf '%-22s %-5s MISSING run dir\n' "$n" "$p" >> "$M"; fail=1; continue; fi
      bash difftest/compare.sh --pair "$p" --name "$n" --out "$C/$p/$n/semantic" "$A" "$B" > "$L.log" 2>&1; rc=$?
      v=$(grep -a '^verdict:' "$L.log" | tail -1 | sed 's/verdict: //')
      tr=$(grep -a '^transcript ' "$L.log" | tail -1 | sed -E 's/.*streams: ([0-9]+) compared, ([0-9]+) identical.*/\2\/\1 streams identical/' | cut -c1-30)
      ua=$(grep -a '^uallow ' "$L.log" | tail -1 | sed 's/^uallow *//')
      [ $rc = 0 ] || fail=1
      bash difftest/compare.sh --strict --pair "$p" --name "$n" --out "$C/$p/$n/strict" "$A" "$B" > "$L-strict.log" 2>&1
      sv=$(grep -a '^verdict:' "$L-strict.log" | tail -1 | sed 's/verdict: //')
      python3 -I qemu/test/tdiff.py --semantic --no-cut --batch-tolerance --label-a "$x" --label-b "$y" "$A/$n.transcript" "$B/$n.transcript" > "$L-nocut.log" 2>&1
      nv=$(grep -a '^verdict:' "$L-nocut.log" | tail -1 | sed 's/verdict: //' | cut -c1-24)
      printf '%-22s %-5s %-44s %-9s %s\n' "$n" "$p" "${v:-ERROR} ($tr)" "${sv:-?}" "${nv:-?}" >> "$M"
      [ -z "$ua" ] || printf '%-28s userspace allow-list: %s\n' "" "$ua" >> "$M"
      # tolerated batching deltas (O-2): info lines under the row, never counted
      bs=$(batch_info "$L.log") bt=$(batch_info "$L-strict.log") bu=$(batch_info "$L-nocut.log")
      if [ -n "$bs$bt$bu" ]; then
        nbatch=$((nbatch + 1))
        printf '%-28s batching (info): %s\n' "" "${bs:-none}" >> "$M"
        [ "$bt" = "$bs" ] || printf '%-28s batching (info, strict): %s\n' "" "${bt:-none}" >> "$M"
        [ "$bu" = "$bs" ] || printf '%-28s batching (info, uncut): %s\n' "" "${bu:-none}" >> "$M"
      fi
    done
  done
  local npass ntot nid
  ntot=$(( ${#NAMES[@]} * ${#PAIRS[@]} ))
  npass=$(grep -cE '^[a-z0-9-]+ +[a-c]-[a-c] +PASS ' "$M")
  nid=$(grep -E '^[a-z0-9-]+ +[a-c]-[a-c] ' "$M" | grep -c 'IDENTICAL$')
  local nsb=0
  for n in "${NAMES[@]}"; do grep -aq '^verdict: PASS' "$LOG_DIR/final-cmp-b-c-$n-strict.log" 2>/dev/null && nsb=$((nsb + 1)); done
  echo "overall: $([ $fail = 0 ] && echo PASS || echo FAIL) ($npass/$ntot semantic PASS, $nid/$ntot uncut IDENTICAL, strict b-c $nsb/${#NAMES[@]} PASS; batching tolerance used (info) in $nbatch of $ntot pairs)" >> "$M"
  cat "$M"
  detail "semantic $npass/$ntot PASS; uncut $nid/$ntot IDENTICAL; strict b-c $nsb/${#NAMES[@]} PASS; batching deltas tolerated (info, O-2) in $nbatch/$ntot pairs -> logs/final-matrix.log"
  # self-tests of the comparison rules (they use the run dirs just produced)
  SELFTEST_LOG=$LOG_DIR/final-selftest-p3ab.log bash difftest/selftest-p3ab.sh; local r1=$?
  keep_log p3-fix-mutations
  python3 -I difftest/selftest-mutations.py; local r2=$?
  restore_log final-mutations p3-fix-mutations
  detail "userspace-norm self-test: $(tail -1 "$LOG_DIR/final-selftest-p3ab.log" | sed 's/^# //'); mutation self-test: $(grep -a '^RESULT:' "$LOG_DIR/final-mutations.log" | tail -1)"
  [ $fail = 0 ] && [ $r1 = 0 ] && [ $r2 = 0 ] || return 1
}

# ------------------------------------------------------------------------------------ stage B8
b8_lists() { echo "$OUT_DIR/drivers/mainline/base/modules-b8.list" "$OUT_DIR/drivers/mainline/debug/modules-b8.list" "$OUT_DIR/drivers/stock/modules-b8.list"; }
b8_payload_files() { echo "$OUT_DIR/userspace/payload/b8" "$OUT_DIR/b8/tsync/bin/tsync-abi" drivers/test/p3/payloads/cli-imu drivers/test/p3/payloads/cli-timesync drivers/test/p3/payloads/tsync-abi scripts/b8-run.sh; }

step_b8_build() {
  local rc=10 l bad=0 f
  # module lists with the B8 modules (written by the drivers step: drivers/build.sh with TSYNC=1)
  for l in $(b8_lists); do
    if [ -f "$l" ]; then echo "ok       $(rel "$l") ($(grep -cvE '^[[:space:]]*(#|$)' "$l") modules)"; else echo "MISSING  $(rel "$l")"; bad=1; fi
  done
  [ $bad = 0 ] || { detail "module lists with the B8 modules missing: run the drivers step (./run-all.sh --only drivers --force)"; return 1; }
  # tsync-abi (static; its own build script)
  if outdated "$OUT_DIR/b8/tsync/bin/tsync-abi" -- userspace/tsync-tests; then
    UT_LOG=$LOG_DIR/b8-final-tsync-tests-build.log bash userspace/build.sh --tsync-tests || { detail "tsync-abi build FAILED (logs/b8-final-tsync-tests-build.log)"; return 1; }
    rc=0
  fi
  # payload b8 is assembled by the userspace step; its run.sh is the sensor-abi definition, which
  # lives outside userspace/ (the userspace step does not see a change there)
  for f in bin/sensor-abi bin/copro-cli-b8 common.sh; do
    [ -f "$OUT_DIR/userspace/payload/b8/$f" ] || { detail "out/userspace/payload/b8/$f missing: run the userspace step (./run-all.sh --only userspace --force)"; return 1; }
  done
  if ! cmp -s drivers/test/p3/payloads/sensor-abi/run.sh "$OUT_DIR/userspace/payload/b8/run.sh"; then
    install -m 0755 drivers/test/p3/payloads/sensor-abi/run.sh "$OUT_DIR/userspace/payload/b8/run.sh"
    echo "payload b8: run.sh refreshed from drivers/test/p3/payloads/sensor-abi/run.sh"; rc=0
  fi
  cmp -s "$OUT_DIR/userspace/bin/sensor-abi" "$OUT_DIR/userspace/payload/b8/bin/sensor-abi" &&
    cmp -s "$OUT_DIR/userspace/bin/copro-cli-b8" "$OUT_DIR/userspace/payload/b8/bin/copro-cli-b8" ||
    { detail "payload b8 binaries differ from out/userspace/bin: run the userspace step"; return 1; }
  for f in drivers/test/p3/payloads/{sensor-abi,cli-imu,cli-timesync,tsync-abi}/run.sh; do sh -n "$f" || return 1; done
  detail "module lists: base $(grep -cvE '^[[:space:]]*(#|$)' "$OUT_DIR/drivers/mainline/base/modules-b8.list"), debug $(grep -cvE '^[[:space:]]*(#|$)' "$OUT_DIR/drivers/mainline/debug/modules-b8.list"), stock $(grep -cvE '^[[:space:]]*(#|$)' "$OUT_DIR/drivers/stock/modules-b8.list") modules (sensor + als + time sync)"
  detail "sensor-abi $(sha16 "$OUT_DIR/userspace/bin/sensor-abi"), copro-cli-b8 $(sha16 "$OUT_DIR/userspace/bin/copro-cli-b8"), tsync-abi $(sha16 "$OUT_DIR/b8/tsync/bin/tsync-abi"); payload b8 $(stamp_of "$OUT_DIR/userspace/payload/b8" | cut -c1-16)"
  return $rc
}

b8_stamp() {   # cfg -> input fingerprint of a configuration's B8 runs
  case "$1" in
    a) stamp_of $(b8_payload_files) "$PSL_BOOT_DIR/boot/kernel" "$OUT_DIR/p3/a/payload/modules-a.list" "$OUT_DIR/p3/a/payload/psl_copro_testctl.ko" \
         "$OUT_DIR/modbuild/stubs" "$OUT_DIR/dts/virt-copro-smp1.dtb" stock/bringup initramfs ;;
    b) stamp_of $(b8_payload_files) "$OUT_DIR/kernel/base/Image" $(kos "$OUT_DIR/drivers/mainline") "$OUT_DIR/drivers/mainline/base/modules-b8.list" \
         "$OUT_DIR/drivers/mainline/base/modules-sensor.list" drivers/test/p3/run-b.sh stock/bringup initramfs ;;
    c) stamp_of $(b8_payload_files) "$PSL_BOOT_DIR/boot/kernel" $(kos "$OUT_DIR/drivers/stock") "$OUT_DIR/drivers/stock/modules-b8.list" \
         "$OUT_DIR/drivers/stock/modules-sensor.list" "$OUT_DIR/dts/virt-copro-smp1.dtb" drivers/test/p3/run-c.sh stock/bringup initramfs ;;
  esac
}
# b8_result DIR : the payload's own result line of a B8 run (from its serial log)
b8_result() {
  grep -a -E '^(sensor-abi: exit status|cli-imu: |cli-timesync: |tsync-abi: exit status)' "$1/serial.log" 2>/dev/null | tail -1 |
    sed -e 's/^sensor-abi: exit status /rc=/' -e 's/^tsync-abi: exit status /rc=/' -e 's/^cli-[a-z]*: //'
}
# b8_run CFG : 5 run names x 2 repetitions (4 QEMUs at a time), verdicts, determinism
b8_run() {
  local c=$1 st n r bad=0 D=$LOG_DIR/b8-final-$1-determinism.log nd=0 npass=0 jobs=() res=""
  st=$(echo "$(qemu_sha) $(b8_stamp "$c")" | shasum -a 256 | cut -c1-64)
  if stamp_ok "b8-$c" "$st"; then detail "unchanged since last PASS: $(prev_detail "b8-$c")"; return 10; fi
  for n in "${B8_NAMES[@]}"; do jobs+=("$c $n 1" "$c $n 2"); done
  mkdir -p "$RA/b8"
  printf '%s\n' "${jobs[@]}" | QEMU_VOLUME=$VOL xargs -P 4 -L 1 bash -c \
    'bash scripts/b8-run.sh "$0" "$1" "$2" > "'"$RA"'/b8/run-$0-$1-$2.txt" 2>&1; echo "$0 $1 rep$2: runner exit $?"'
  : > "$D"
  for n in "${B8_NAMES[@]}"; do
    local d=$B8/$c/$n same=1 f v1 v2
    v1=$(grep -a '^\[bringup\] verdict' "$d/serial.log" 2>/dev/null | tail -1)
    v2=$(grep -a '^\[bringup\] verdict' "$d/rerun/serial.log" 2>/dev/null | tail -1)
    [ "$v1" = "[bringup] verdict=PASS" ] && npass=$((npass + 1))
    [ "$v2" = "[bringup] verdict=PASS" ] && npass=$((npass + 1))
    grep -aq '^psl-init: done.*payload_rc=0' "$d/serial.log" 2>/dev/null && grep -aq '^psl-init: done.*payload_rc=0' "$d/rerun/serial.log" 2>/dev/null || bad=1
    for f in "$n.transcript" sensor-tap.txt tsync-tap.txt cli.txt; do
      [ -f "$d/$f" ] || [ -f "$d/rerun/$f" ] || continue
      if cmp -s "$d/$f" "$d/rerun/$f"; then echo "$n $f: identical ($(wc -l < "$d/$f" | tr -d ' ') lines, sha256 $(sha16 "$d/$f"))" >> "$D"
      else echo "$n $f: DIFFERENT between the two runs" >> "$D"; same=0; fi
    done
    if [ $same = 1 ] && [ -f "$d/$n.transcript" ]; then echo "$n verdict: DETERMINISTIC" >> "$D"; nd=$((nd + 1)); else echo "$n verdict: NOT DETERMINISTIC" >> "$D"; fi
    echo "$n: ${v1:-no verdict} / ${v2:-no verdict}; $(b8_result "$d"); kernel problem lines $(($(wc -l < "$d/kernel.txt" 2>/dev/null || echo 1) - 1))"
    res+="${res:+, }$n $(b8_result "$d")"
  done
  cat "$D"
  rm -rf "$RA/b8"
  [ "$npass" = $((2 * ${#B8_NAMES[@]})) ] && [ "$nd" = "${#B8_NAMES[@]}" ] || bad=1
  detail "${#B8_NAMES[@]} names x 2 runs: $npass/$((2 * ${#B8_NAMES[@]})) verdict=PASS, $nd/${#B8_NAMES[@]} deterministic (raw transcript + user output) -> $(rel "$D")"
  detail "$res"
  [ $bad = 0 ] || return 1
  stamp_set "b8-$c" "$st"
}
step_b8_a() { b8_run a; }
step_b8_b() { b8_run b; }
step_b8_c() { b8_run c; }

step_b8_compare() {
  local C=$RA/b8cmp M=$LOG_DIR/b8-final-matrix.log n p x y v sv rc fail=0 tr uo k
  rm -rf "$C"; mkdir -p "$C"
  {
    echo "# B8 matrix (run-all.sh b8-compare) $(date -u +%FT%TZ)"
    echo "# compare.sh $(sha16 difftest/compare.sh)  payload-norm $(sha16 difftest/payload-norm.py)  tnorm $(sha16 qemu/test/tnorm.py)  tdiff $(sha16 qemu/test/tdiff.py)  tdiff-allow $(sha16 qemu/test/tdiff-allow.txt) ($(grep -cvE '^[[:space:]]*(#|$)' qemu/test/tdiff-allow.txt) entries, the P3 ones; none added for B8)"
    echo "# user output = the TAP / CLI section of the run (sensor-tap.txt, tsync-tap.txt, cli.txt), byte for byte; rules U6 and N19: docs/b8-integration.md"
    printf '%-13s %-5s %-11s %-44s %s\n' NAME PAIR "USER OUTPUT" "SEMANTIC (verdict)" STRICT
  } > "$M"
  for n in "${B8_NAMES[@]}"; do
    for p in "${PAIRS[@]}"; do
      x=${p%-*} y=${p#*-}
      local A=$B8/$x/$n B=$B8/$y/$n L=$LOG_DIR/b8-final-cmp-$p-$n
      if [ ! -d "$A" ] || [ ! -d "$B" ]; then printf '%-13s %-5s MISSING run dir\n' "$n" "$p" >> "$M"; fail=1; continue; fi
      bash difftest/compare.sh --pair "$p" --name "$n" --out "$C/$p/$n" "$A" "$B" > "$L.log" 2>&1; rc=$?
      v=$(grep -a '^verdict:' "$L.log" | tail -1 | sed 's/verdict: //')
      tr=$(grep -a '^transcript ' "$L.log" | tail -1 | sed -E 's/.*streams: ([0-9]+) compared, ([0-9]+) identical.*/\2\/\1 streams identical/' | cut -c1-30)
      uo=""
      for k in sensor-tap tsync-tap cli; do
        grep -aqE "^$k +IDENTICAL" "$L.log" && uo=IDENTICAL
        grep -aqE "^$k +(DIFFERENT|ONLY)" "$L.log" && uo=DIFFERENT
      done
      [ $rc = 0 ] && [ "$uo" = IDENTICAL ] || fail=1
      bash difftest/compare.sh --strict --pair "$p" --name "$n" "$A" "$B" > "$L-strict.log" 2>&1
      sv=$(grep -a '^verdict:' "$L-strict.log" | tail -1 | sed 's/verdict: //')
      printf '%-13s %-5s %-11s %-44s %s\n' "$n" "$p" "${uo:-MISSING}" "${v:-ERROR} ($tr)" "${sv:-?}" >> "$M"
      k=$(batch_info "$L.log")
      [ -z "$k" ] || printf '%-19s batching (info): %s\n' "" "$k" >> "$M"
    done
  done
  rm -rf "$C"
  local npass ntot nuo nsb=0
  ntot=$(( ${#B8_NAMES[@]} * ${#PAIRS[@]} ))
  npass=$(grep -cE '^[a-z0-9-]+ +[a-c]-[a-c] +[A-Z]+ +PASS ' "$M")
  nuo=$(grep -cE '^[a-z0-9-]+ +[a-c]-[a-c] +IDENTICAL ' "$M")
  for n in "${B8_NAMES[@]}"; do grep -aq '^verdict: PASS' "$LOG_DIR/b8-final-cmp-b-c-$n-strict.log" 2>/dev/null && nsb=$((nsb + 1)); done
  echo "overall: $([ $fail = 0 ] && echo PASS || echo FAIL) (user output $nuo/$ntot IDENTICAL, semantic $npass/$ntot PASS, strict b-c $nsb/${#B8_NAMES[@]} PASS)" >> "$M"
  cat "$M"
  detail "user output $nuo/$ntot IDENTICAL; semantic $npass/$ntot PASS; strict b-c $nsb/${#B8_NAMES[@]} PASS -> logs/b8-final-matrix.log"
  # injected-defect test of the B8 comparison (uses the run dirs just compared)
  python3 -I difftest/selftest-b8-mutations.py > /dev/null; local r2=$?
  detail "B8 mutation self-test: $(grep -a '^RESULT:' "$LOG_DIR/b8-final-mutations.log" | tail -1) -> logs/b8-final-mutations.log"
  [ $fail = 0 ] && [ $r2 = 0 ] || return 1
}

step_b8_debug() {
  local n bad=0 res="" jobs=() npass=0
  [ -f "$OUT_DIR/drivers/mainline/debug/modules-b8.list" ] || { detail "out/drivers/mainline/debug/modules-b8.list missing (drivers step)"; return 1; }
  for n in "${B8_NAMES[@]}"; do jobs+=("bd $n 1"); done
  mkdir -p "$RA/b8"
  printf '%s\n' "${jobs[@]}" | QEMU_VOLUME=$VOL xargs -P 3 -L 1 bash -c \
    'bash scripts/b8-run.sh "$0" "$1" "$2" > "'"$RA"'/b8/run-$0-$1-$2.txt" 2>&1; echo "$0 $1 rep$2: runner exit $?"'
  rm -rf "$RA/b8"
  for n in "${B8_NAMES[@]}"; do
    local d=$B8/bd/$n kp same=""
    kp=$(($(wc -l < "$d/kernel.txt" 2>/dev/null || echo 1) - 1))
    grep -aq '^\[bringup\] verdict=PASS' "$d/serial.log" 2>/dev/null && grep -aq '^psl-init: done.*payload_rc=0' "$d/serial.log" && [ "$kp" = 0 ] && npass=$((npass + 1)) || bad=1
    case "$n" in   # same schedule-independent user output as the base kernel (the time-sync names use a later T0)
      sensor-abi|sensor-timer) cmp -s "$d/sensor-tap.txt" "$B8/b/$n/sensor-tap.txt" && same=", TAP = b" || same=", TAP differs from b" ;;
      cli-imu) cmp -s "$d/cli.txt" "$B8/b/$n/cli.txt" && same=", CLI = b" || same=", CLI differs from b" ;;
    esac
    echo "$n: $(grep -a '^\[bringup\] verdict' "$d/serial.log" 2>/dev/null | tail -1); $(b8_result "$d"); kernel problem lines $kp$same"
    res+="${res:+, }$n $(b8_result "$d") kernel-problems=$kp$same"
  done
  detail "debug kernel: $npass/${#B8_NAMES[@]} runs PASS with payload_rc=0 and no kernel problem line (KASAN / lockdep / kmemleak / UBSAN / DMA-API scan of run-b.sh)"
  detail "$res"
  [ $bad = 0 ] || return 1
  return 11
}

step_b_debug() {
  local names=(scenario-static scenario-vendor cli abi-common abi-disruptive stack) n sum=$LOG_DIR/final-bd-final-debug.log dn=()
  for n in "${names[@]}"; do dn+=("$n-debug"); done
  [ -d "$OUT_DIR/p3/b/scenario-static-debug" ] && bash scripts/run-fingerprint.sh b "${dn[@]}" > "$RA/fp/bd-before.txt"
  bash drivers/test/p3/final-b.sh --variant debug --log-prefix final-bd --timeout 2400 --qemu-volume "$VOL" \
    --payload-root out/p3/a/payload "${names[@]}"
  local nd npass
  nd=$(grep -cE 'verdict: DETERMINISTIC$' "$sum"); npass=$(grep -c 'verdict=PASS' "$sum")
  local cmpres="" ncmp=0
  # abi-disruptive: the userspace allow-list U-1 (lr16, stock behaviour) covers the pair label a-bd
  for n in scenario-static scenario-vendor cli abi-common abi-disruptive; do
    bash difftest/compare.sh --pair a-bd --name "$n" "$OUT_DIR/p3/a/$n" "$OUT_DIR/p3/b/$n-debug" > "$LOG_DIR/final-cmp-a-bd-$n.log" 2>&1 && ncmp=$((ncmp + 1))
    cmpres+=" $n=$(grep -a '^verdict:' "$LOG_DIR/final-cmp-a-bd-$n.log" | tail -1 | sed 's/verdict: //')"
  done
  local stk nok
  stk=$(grep -a 'RESULT pass=' "$OUT_DIR/p3/b/stack-debug/serial.log" 2>/dev/null | tail -1 | sed 's/.*RESULT //')
  nok=$(grep -ac '^not ok' "$OUT_DIR/p3/b/abi-disruptive-debug/abi.results" 2>/dev/null)
  detail "debug: $npass/12 verdict=PASS, $nd/6 deterministic; vs a:$cmpres; stack-debug ${stk:-missing}; abi-disruptive-debug ${nok:-?} not ok (O-1 closed, docs/p3-fixes.md §6)"
  bash scripts/run-fingerprint.sh b "${dn[@]}" > "$RA/fp/bd-after.txt"
  if [ -s "$RA/fp/bd-before.txt" ]; then
    bash scripts/run-fingerprint.sh --compare "$RA/fp/bd-before.txt" "$RA/fp/bd-after.txt" > "$LOG_DIR/final-bd-reproduction.log"
    detail "$(head -1 "$LOG_DIR/final-bd-reproduction.log") -> logs/final-bd-reproduction.log"
  fi
  [ "$npass" = 12 ] && [ "$nd" = 6 ] && [ "$ncmp" = 5 ] || return 1
  echo "$stk" | grep -q 'fail=0' || return 1
  return 11
}

step_faults() {
  local jobs=("a devorder" "b devorder" "c devorder" "b apmap" "c apmap" "a lr16obs" "b lr16obs" "c lr16obs"
              "a boot bootstall2600" "b boot bootstall1800" "b boot bootstall2600" "b boot bootstall4600" "b boot bootstall6"
              "c boot bootstall1800" "c boot bootstall3200" "c boot bootstall5200" "c boot bootstall6"
              "b ipcstall stalloff" "c ipcstall stalloff")
  bash drivers/test/p3/fix/build-ft.sh || return 1
  FIX_TAG=final QEMU_VOLUME=$VOL bash drivers/test/p3/fix/queue.sh -j 4 "${jobs[@]}"
  local j f r ok=0 bad=0 sum=$LOG_DIR/final-faults-summary.log
  : > "$sum"
  for j in "${jobs[@]}"; do
    set -- $j
    f=$LOG_DIR/p3-fix-$1-$2${3:+-$3}-final.log
    r=$(grep -a 'flt: RESULT' "$f" 2>/dev/null | tail -1 | sed 's/.*flt: //')
    printf '%-26s %s\n' "$1-$2${3:+-$3}" "${r:-no result}" >> "$sum"
    case "$r" in *fail=0*) ok=$((ok + 1)) ;; *) bad=$((bad + 1)) ;; esac
  done
  cat "$sum"
  detail "${#jobs[@]} fault/life-cycle runs: $ok with fail=0, $bad with failures (a-lr16obs: 2 expected stock failures, docs/p3-fixes.md §3.3) -> $(rel "$sum")"
  return 11
}

# ------------------------------------------------------------------------------------ stage B6
b6_mods() { echo "$OUT_DIR/drivers/mainline/base/modules-hdma.list" "$OUT_DIR/drivers/mainline/debug/modules-hdma.list" "$OUT_DIR/drivers/stock/modules-hdma.list"; }
b6_stock_ko() { echo "$OUT_DIR/b6/hdma-test/psl_copro_hdma_test/psl_copro_hdma_test.ko"; }
b6_files() { echo drivers/test/b6/h12/run.sh scripts/b6-run.sh difftest/b6-matrix.sh difftest/b6-expect; }

step_b6_build() {
  local rc=10 l bad=0 t
  # the three module lists with dw-edma, the glue and the test client (HDMA=1)
  for t in mainline:base mainline:debug stock:; do
    local tgt=${t%%:*} var=${t#*:}
    l=$OUT_DIR/drivers/$tgt${var:+/$var}/modules-hdma.list
    if ! outdated "$l" -- drivers/psl_dw_edma drivers/psl_vivian_hdma drivers/psl_hdma_test drivers/build.sh; then
      echo "ok       $(rel "$l") ($(grep -cvE '^[[:space:]]*(#|$)' "$l") modules)"
      continue
    fi
    local args=(HDMA=1)
    [ "$var" != debug ] || args+=(DEBUG=1)
    echo "building the B6 modules for $tgt${var:+/$var}"
    env "${args[@]}" DRV_LOG=$LOG_DIR/b6-final-drivers-$tgt${var:+-$var}.log bash drivers/build.sh "$tgt" psl_dw_edma ||
      { detail "drivers/build.sh $tgt (HDMA=1) FAILED (logs/b6-final-drivers-$tgt${var:+-$var}.log)"; return 1; }
    rc=0
  done
  for l in $(b6_mods); do [ -f "$l" ] || { echo "MISSING  $(rel "$l")"; bad=1; }; done
  [ $bad = 0 ] || { detail "module lists with the B6 modules missing"; return 1; }
  # our client of the stock copro_hdma API (configuration a), ACK route
  if outdated "$(b6_stock_ko)" -- stock/hdma-test "$OUT_DIR/modbuild/Module.symvers"; then
    bash stock/hdma-test/build.sh > /dev/null || { detail "stock/hdma-test/build.sh FAILED (logs/b6-hdma-test-build.log)"; return 1; }
    rc=0
  fi
  grep -a 'RESULT:\|^sha256' "$LOG_DIR/b6-hdma-test-build.log" | tail -2
  sh -n drivers/test/b6/h12/run.sh || return 1
  detail "module lists: base $(grep -cvE '^[[:space:]]*(#|$)' "$OUT_DIR/drivers/mainline/base/modules-hdma.list"), debug $(grep -cvE '^[[:space:]]*(#|$)' "$OUT_DIR/drivers/mainline/debug/modules-hdma.list"), stock $(grep -cvE '^[[:space:]]*(#|$)' "$OUT_DIR/drivers/stock/modules-hdma.list") modules (psl_dw_edma + psl_vivian_hdma + psl_hdma_test)"
  detail "psl_dw_edma $(sha16 "$OUT_DIR/drivers/mainline/psl_dw_edma/psl_dw_edma.ko"), psl_vivian_hdma $(sha16 "$OUT_DIR/drivers/mainline/psl_vivian_hdma/psl_vivian_hdma.ko"), psl_hdma_test $(sha16 "$OUT_DIR/drivers/mainline/psl_hdma_test/psl_hdma_test.ko"); stock client $(sha16 "$(b6_stock_ko)")"
  return $rc
}

b6_stamp() {   # cfg -> input fingerprint of a configuration's B6 runs
  case "$1" in
    a) stamp_of $(b6_files) "$PSL_BOOT_DIR/boot/kernel" "$OUT_DIR/p3/a/payload/modules-a.list" \
         "$(b6_stock_ko)" "$OUT_DIR/p3/a/payload/cli-ref/bin/p3-simctl" "$OUT_DIR/modbuild/stubs" \
         "$OUT_DIR/dts/virt-copro-smp1.dtb" stock/bringup initramfs ;;
    b) stamp_of $(b6_files) "$OUT_DIR/kernel/base/Image" $(kos "$OUT_DIR/drivers/mainline") \
         "$OUT_DIR/drivers/mainline/base/modules-hdma.list" "$OUT_DIR/p3/a/payload/cli-ref/bin/p3-simctl" \
         stock/bringup initramfs ;;
    c) stamp_of $(b6_files) "$PSL_BOOT_DIR/boot/kernel" $(kos "$OUT_DIR/drivers/stock") \
         "$OUT_DIR/drivers/stock/modules-hdma.list" "$OUT_DIR/p3/a/payload/cli-ref/bin/p3-simctl" \
         "$OUT_DIR/dts/virt-copro-smp1.dtb" stock/bringup initramfs ;;
  esac
}
# b6_run CFG : the run names x 2 repetitions (4 QEMUs at a time), verdicts, determinism
b6_run() {
  local c=$1 st n bad=0 D=$LOG_DIR/b6-final-$1-determinism.log nd=0 npass=0 jobs=() res="" names=()
  st=$(echo "$(qemu_sha) $(b6_stamp "$c")" | shasum -a 256 | cut -c1-64)
  if stamp_ok "b6-$c" "$st"; then detail "unchanged since last PASS: $(prev_detail "b6-$c")"; return 10; fi
  names=("${B6_NAMES[@]}")
  [ "$c" != a ] || names+=("${B6_A_ONLY[@]}")
  for n in "${names[@]}"; do jobs+=("$c $n 1" "$c $n 2"); done
  mkdir -p "$RA/b6"
  printf '%s\n' "${jobs[@]}" | QEMU_VOLUME=$VOL xargs -P 4 -L 1 bash -c \
    'bash scripts/b6-run.sh "$0" "$1" "$2" > "'"$RA"'/b6/run-$0-$1-$2.txt" 2>&1; echo "$0 $1 rep$2: runner exit $?"'
  : > "$D"
  for n in "${names[@]}"; do
    local d=$B6/$c/$n same=1 f
    for f in verdict; do :; done
    grep -aq '^verdict: PASS' "$d/summary.txt" 2>/dev/null && npass=$((npass + 1)) || bad=1
    grep -aq '^verdict: PASS' "$d/rerun/summary.txt" 2>/dev/null && npass=$((npass + 1)) || bad=1
    for f in "$n.transcript" stdout.txt; do
      [ -f "$d/$f" ] || { same=0; continue; }
      if cmp -s "$d/$f" "$d/rerun/$f"; then echo "$n $f: identical ($(wc -l < "$d/$f" | tr -d ' ') lines, sha256 $(sha16 "$d/$f"))" >> "$D"
      else echo "$n $f: DIFFERENT between the two runs" >> "$D"; same=0; fi
    done
    if [ $same = 1 ]; then echo "$n verdict: DETERMINISTIC" >> "$D"; nd=$((nd + 1))
    else echo "$n verdict: NOT DETERMINISTIC" >> "$D"; fi
    echo "$n: $(grep -a '^results:' "$d/summary.txt" 2>/dev/null); kernel problem lines $(($(wc -l < "$d/kernel.txt" 2>/dev/null || echo 1) - 1))"
    res+="${res:+, }$n $(sed -n 's/^results: //p' "$d/summary.txt" 2>/dev/null | sed 's/ RESULT lines,/ results,/')"
  done
  cat "$D"
  rm -rf "$RA/b6"
  [ "$npass" = $((2 * ${#names[@]})) ] && [ "$nd" = "${#names[@]}" ] || bad=1
  detail "${#names[@]} names x 2 runs: $npass/$((2 * ${#names[@]})) verdict=PASS, $nd/${#names[@]} deterministic (raw transcript + user output) -> $(rel "$D")"
  detail "$res"
  [ $bad = 0 ] || return 1
  stamp_set "b6-$c" "$st"
}
step_b6_a() { b6_run a; }
step_b6_b() { b6_run b; }
step_b6_c() { b6_run c; }

step_b6_compare() {
  bash difftest/b6-matrix.sh > /dev/null 2>&1; local r1=$?
  local M=$LOG_DIR/b6-final-matrix.log
  [ -f "$M" ] || { detail "difftest/b6-matrix.sh wrote no matrix"; return 1; }
  grep -aE '^(xfer|conc|errors|align) |^overall|^align ' "$M"
  detail "$(grep -a '^overall:' "$M" | sed 's/^overall: //') -> logs/b6-final-matrix.log"
  python3 -I difftest/selftest-b6-mutations.py > /dev/null 2>&1; local r2=$?
  detail "B6 mutation self-test: $(grep -a '^RESULT:' "$LOG_DIR/b6-final-mutations.log" | tail -1) -> logs/b6-final-mutations.log"
  [ $r1 = 0 ] && [ $r2 = 0 ] || return 1
}

step_b6_debug() {
  local n bad=0 res="" jobs=() npass=0
  [ -f "$OUT_DIR/drivers/mainline/debug/modules-hdma.list" ] || { detail "out/drivers/mainline/debug/modules-hdma.list missing (b6-build)"; return 1; }
  for n in "${B6_NAMES[@]}"; do jobs+=("bd $n 1"); done
  mkdir -p "$RA/b6"
  printf '%s\n' "${jobs[@]}" | QEMU_VOLUME=$VOL xargs -P 3 -L 1 bash -c \
    'bash scripts/b6-run.sh "$0" "$1" "$2" > "'"$RA"'/b6/run-$0-$1-$2.txt" 2>&1; echo "$0 $1 rep$2: runner exit $?"'
  rm -rf "$RA/b6"
  for n in "${B6_NAMES[@]}"; do
    local d=$B6/bd/$n kp same=""
    kp=$(($(wc -l < "$d/kernel.txt" 2>/dev/null || echo 1) - 1))
    grep -aq '^verdict: PASS' "$d/summary.txt" 2>/dev/null && [ "$kp" = 0 ] && npass=$((npass + 1)) || bad=1
    case "$n" in
      xfer|errors) cmp -s "$d/stdout.txt" "$B6/b/$n/stdout.txt" && same=", user output = b" || same=", user output differs from b" ;;
    esac
    echo "$n: $(grep -a '^results:' "$d/summary.txt" 2>/dev/null); kernel problem lines $kp$same"
    res+="${res:+, }$n kernel-problems=$kp$same"
  done
  detail "debug kernel: $npass/${#B6_NAMES[@]} runs PASS with no kernel problem line (KASAN / lockdep / kmemleak / UBSAN / DMA-API scan)"
  detail "$res"
  [ $bad = 0 ] || return 1
  return 11
}

step_a_sensor() {   # configuration a with the stock sensor modules (no own drivers involved)
  local st w=$RA/a-sensor rc=0 i det=differs
  st=$(echo "$(qemu_sha) $(stamp_of "$PSL_BOOT_DIR/boot/kernel" "$OUT_DIR/modbuild/stubs" \
        "$OUT_DIR/dts/virt-copro-smp1.dtb" stock/bringup initramfs userspace/sensor-tests)" | shasum -a 256 | cut -c1-64)
  if stamp_ok a-sensor "$st"; then detail "unchanged since last PASS: $(prev_detail a-sensor)"; return 10; fi
  rm -rf "$w"; mkdir -p "$w"
  for i in 1 2; do
    bash stock/bringup/b8-sensor-demo.sh --log "final-a-sensor-$i" --workdir "$w/r$i" \
      --transcript "$w/r$i.transcript" || rc=1
    rm -f "$w/r$i/initramfs.cpio.gz"
  done
  cmp -s "$w/r1.transcript" "$w/r2.transcript" && det=identical
  [ "$det" = identical ] || rc=1
  detail "$(grep -a 'sensor-smoke: ' "$LOG_DIR/final-a-sensor-1.log" | tail -1 | sed 's/^.*sensor-smoke: /sensor-smoke: /'); $(grep -a '^\[bringup\] init:' "$LOG_DIR/final-a-sensor-1.log" | sed 's/^\[bringup\] init: //'); two runs: transcript $det -> logs/final-a-sensor-1.log"
  [ $rc = 0 ] || return 1
  stamp_set a-sensor "$st"
}

# B11: the frame tap with a guest that draws (docs/b11-frame-interface.md section 9). Needs
# out/export/emu, which scripts/b10k-build.sh produces; without it the step reports SKIP.
step_b11_frame() {
  local st w=$OUT_DIR/b11/run-emu rc=0
  if [ ! -f out/export/emu/Image ] || [ ! -f out/export/emu/kernelrelease ]; then
    detail "SKIP: no out/export/emu (scripts/b10k-build.sh all builds it; docs/b10-emu-kernel.md)"
    return 10
  fi
  st=$(echo "$(qemu_sha) $(stamp_of out/export/emu/Image scripts/b11-run-frame.sh \
        userspace/tools/frame-mark.py stock/bringup initramfs)" | shasum -a 256 | cut -c1-64)
  if stamp_ok b11-frame "$st"; then detail "unchanged since last PASS: $(prev_detail b11-frame)"; return 10; fi
  # the script's own stdout carries the [b11] evidence-table lines; capture them here instead of
  # grepping the step log, which is still open for writing while this function runs
  local out
  out=$(bash scripts/b11-run-frame.sh --log final-b11-frame-run 2>&1) || rc=1
  printf '%s\n' "$out"
  detail "$(printf '%s\n' "$out" | grep -a '^\[bringup\] verdict=' | tail -1); $(printf '%s\n' "$out" | grep -a '^\[b11\] rows=' | tail -1); $(printf '%s\n' "$out" | grep -a '^\[b11\] frame-table' | tail -1) -> logs/final-b11-frame-run.log"
  rm -f "$w/work/initramfs.cpio.gz"
  [ $rc = 0 ] || return 1
  stamp_set b11-frame "$st"
}

# B13: the eye backend, judged on the straight case and on two reverse cases
# (docs/b13-eye-backend.md section 6). Three guest boots; needs out/export/emu like b11-frame.
step_b13_eyes() {
  local st rc=0 out
  if [ ! -f out/export/emu/Image ]; then
    detail "SKIP: no out/export/emu (scripts/b10k-build.sh all builds it)"
    return 10
  fi
  st=$(echo "$(qemu_sha) $(stamp_of out/export/emu/Image scripts/b13-run-eyes.sh \
        scripts/b13-judge.py scripts/b11-run-frame.sh userspace/tools/frame-mark.py \
        stock/bringup initramfs)" | shasum -a 256 | cut -c1-64)
  if stamp_ok b13-eyes "$st"; then detail "unchanged since last PASS: $(prev_detail b13-eyes)"; return 10; fi
  out=$(bash scripts/b13-run-eyes.sh 2>&1) || rc=1
  printf '%s\n' "$out"
  detail "$(printf '%s\n' "$out" | grep -a '^\[b13\] cases:' | tail -1); $(printf '%s\n' "$out" | grep -a '^\[b13\] eyes verdict=' | tail -1) -> logs/b13-eyes-chain.log"
  rm -f "$OUT_DIR/b11/run-emu/work/initramfs.cpio.gz"
  [ $rc = 0 ] || return 1
  stamp_set b13-eyes "$st"
}

step_b12_display() {
  local st rc=0 out
  if [ ! -f out/export/emu/Image ]; then
    detail "SKIP: no out/export/emu (scripts/b10k-build.sh all builds it)"
    return 10
  fi
  if [ ! -x out/b10k/kdir/build-ext-module.sh ]; then
    detail "SKIP: no out/b10k/kdir (scripts/b10k-build.sh prepare builds it)"
    return 10
  fi
  st=$(echo "$(qemu_sha) $(stamp_of out/export/emu/Image scripts/b12-run-display.sh \
        scripts/b12-build-ap.sh kmod/bd-display userspace/vst userspace/tools/frame-mark.py \
        stock/bringup initramfs)" | shasum -a 256 | cut -c1-64)
  if stamp_ok b12-display "$st"; then detail "unchanged since last PASS: $(prev_detail b12-display)"; return 10; fi
  bash scripts/b12-build-ap.sh all || { detail "FAIL: the AP side did not build"; return 1; }
  out=$(bash scripts/b12-run-display.sh 2>&1) || rc=1
  printf '%s\n' "$out"
  detail "$(printf '%s\n' "$out" | grep -a '^\[b12\] recorded=' | tail -1); $(printf '%s\n' "$out" | grep -a '^\[b12\] display verdict=' | tail -1) -> logs/b12-display.log"
  rm -f "$OUT_DIR/b12/run/work/initramfs.cpio.gz"
  [ $rc = 0 ] || return 1
  stamp_set b12-display "$st"
}

step_b16_dfs() {
  local st rc=0 out
  st=$(stamp_of userspace/dfs userspace/tools/dfs-patterns.py)
  if stamp_ok b16-dfs "$st"; then detail "unchanged since last PASS: $(prev_detail b16-dfs)"; return 10; fi
  out=$(bash userspace/dfs/build.sh all 2>&1) || rc=1
  printf '%s\n' "$out"
  detail "$(grep -acE '^ok ' "$LOG_DIR/b16-dfs-test.log" 2>/dev/null || echo 0) checks ok, $(grep -acE '^not ok' "$LOG_DIR/b16-dfs-test.log" 2>/dev/null || echo 0) failed; $(printf '%s\n' "$out" | grep -a 'still unset' | tail -1 | sed 's/.*psl-dfs-decode: //') -> logs/b16-dfs-test.log"
  [ $rc = 0 ] || return 1
  stamp_set b16-dfs "$st"
}

step_summary() {   # the step log logs/final-summary.log is the table
  local s line F=$RA/summary.txt tt
  tt=$(( $(date +%s) - T0 ))
  {
    echo "# stage B run-all summary $(date -u +%FT%TZ)"
    echo "# model: $(grep -E '^(build_id|qemu_binary_sha256)=' qemu/MODEL_VERSION | tr '\n' ' ')"
    printf '%-10s %-11s %6s  %-34s %s\n' STEP RESULT TIME LOG DETAIL
    for s in "${DEFAULT_STEPS[@]}" ${OPTIONAL_STEPS[@]+"${OPTIONAL_STEPS[@]}"}; do
      [ "$s" = summary ] && continue
      if [ -f "$ST/$s" ]; then
        local sr stt sl sw sd
        IFS='|' read -r sr stt sl sw sd < "$ST/$s"
        printf '%-10s %-11s %5ss  %-34s %s\n' "$s" "$sr" "$stt" "$sl" "$sd"
      else
        printf '%-10s %-11s %6s  %-34s %s\n' "$s" "not-run" "" "" ""
      fi
    done
    echo
    [ -f "$LOG_DIR/final-matrix.log" ] && cat "$LOG_DIR/final-matrix.log"
    echo
    [ -f "$LOG_DIR/b8-final-matrix.log" ] && { cat "$LOG_DIR/b8-final-matrix.log"; echo; }
    [ -f "$LOG_DIR/b6-final-matrix.log" ] && { grep -avE '^( |--- )' "$LOG_DIR/b6-final-matrix.log"; echo; }
    for s in a; do [ -f "$LOG_DIR/final-$s-reproduction.log" ] && echo "config $s $(head -1 "$LOG_DIR/final-$s-reproduction.log"); $(tail -1 "$LOG_DIR/final-$s-reproduction.log")"; done
    echo
    echo "run time (this invocation): $((tt / 60)) min $((tt % 60)) s"
    echo "disk: stageb-qemu $(du -sh "$S" | cut -f1) (out $(du -sh "$OUT_DIR" | cut -f1), logs $(du -sh "$LOG_DIR" | cut -f1), cache $(du -sh "$CACHE_DIR" | cut -f1)); host free $(df -h "$S" | awk 'NR==2 {print $4}')"
    echo "docker (stage B): volumes $(docker system df -v 2>/dev/null | awk '/^psl-stageb-/ && NF==3 {printf "%s %s; ", $1, $3}')image $(docker images --format '{{.Repository}}:{{.Tag}} {{.Size}}' | grep '^psl-stageb-' | tr '\n' ' ')"
  } > "$F"
  cat "$F"
  return 0
}

# ------------------------------------------------------------------------------------ main
for s in "${STEPS[@]}"; do
  if ! run_step "$s"; then
    echo
    echo "run-all.sh: STOPPED at step '$s' (FAIL). Log: $(rel "$(steplog "$s")"). Fix the cause and resume with: ./run-all.sh --from $s"
    run_step summary > /dev/null 2>&1; echo; cat "$RA/summary.txt"
    echo "summary: logs/final-summary.log; total $(( $(date +%s) - T0 )) s"
    exit 1
  fi
done
case " ${STEPS[*]} " in *" summary "*) echo; cat "$RA/summary.txt" ;; esac
T=$(( $(date +%s) - T0 ))
echo
echo "run-all.sh: done, all selected steps passed. Total time $((T / 60)) min $((T % 60)) s; disk used by stageb-qemu $(du -sh "$S" | cut -f1). Summary: logs/final-summary.log"
