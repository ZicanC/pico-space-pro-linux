#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# run-c.sh - P3 configuration (c): STOCK GKI 6.12.58-android16-6 Image + the clean-room drivers
# built via the ACK route (drivers/build.sh stock -> out/drivers/stock/modules.list: signed stock
# rpmsg_ns.ko + virtio_rpmsg_bus.ko from /fwfs, then psl_vivian_pci, psl_vivian_mbox, psl_liteipc,
# psl_vivian_virtio, psl_literpc, psl_litequeue, psl_vivian_testctl) + vivian-ep, one payload,
# one boot. NO stock copro module and NO msm / ipc-logging stub is loaded: the copro nodes of
# the virt-copro DTB stay unbound (only their reserved memory is used: B1 attaches the endpoint's
# DT memory-region copro_mem_region, the same CMA pool the stock copro_pci uses in (a)).
# Produces a self-contained run directory for difftest/compare.sh (same layout as out/p3/a).
#
#   drivers/test/p3/run-c.sh [options] NAME
#
# NAME (payloads from --payload-root, default out/p3/a/payload = the frozen (a) snapshot; the
# kernel command line, device properties and topology are exactly those of out/p3/a/<NAME>/run.args):
#   scenario-static        scenario, psl.ut.variant=static psl.ut.strace=1
#   scenario-dl            scenario, psl.ut.variant=dl (alias scenario-dlopen)
#   scenario-vendor        scenario-vendor (vendor bionic literpc.so / lite_queue.so)
#   scenario-static-topo2  scenario-static on topology 2 (root port + switch, 04:00.0)
#   abi-common             abi-common (abi-tests --no-traps, then echo __END__; p3-ab)
#   cli                    cli-ref, psl.ut.cli_timeout=60, pose-producer=on
#   abi                    abi, default arguments (auto: traps lr15/lq20 run on our stack)
#   abi-notraps            abi, psl.ut.abi=--no-traps (no __END__)
#   dtcheck                drivers/test/p3/payloads/c-dtcheck (+ common.sh of the scenario payload):
#                          lists /proc/modules, the DT copro-class platform devices and their
#                          driver (must be none), the PCI devices and their driver
#   stack                  life-cycle payload drivers/test/p3/payloads/stack (shared with (b)): scenario,
#                          3x full rmmod/reload, other load order, partial reloads, PCI unbind/bind
#                          (+ held files), remove/rescan, abi-tests --disruptive --exhaustive with
#                          ulimit -n 4096; scenario payload + frozen abi-tests / copro-cli
#   sensor-load            (B8, implies SENSOR=1) drivers/test/p3/payloads/sensor-load (shared
#                          with (b)): sensor modules loaded and bound, /dev/copro_* nodes, open
#   sensor-abi             (B8, implies SENSOR=1) out/userspace/payload/b8: userspace/sensor-tests
#                          sensor-abi (TAP); arguments with --append psl.ut.sensor=A[,B..]
#   sensor-smoke           (B8, implies SENSOR=1) out/b8/sensor-smoke/payload (sensor-smoke)
#   sensor-cycle           (B8, implies SENSOR=1) life cycle: payloads/sensor-cycle (link cycle
#                          with a configured node, module unload / reload; build.sh there first)
#   sensor-timer, cli-imu, cli-timesync, tsync-abi   (B8) as in run-b.sh; the last two imply
#                          TSYNC=1 (psl_time_sync.ko, counter at 19.2 MHz)
#
# Environment: SENSOR=1 (B8 opt-in, docs/b8-driver.md) loads the sensor modules as well: the
# default module list becomes out/drivers/stock/modules-sensor.list, the run directory
# out/b8/c/<NAME>/ and the default log prefix b8-c. Without it nothing changes.
#
# Options:
#   --rep N               1 -> out/p3/c/<NAME>/, 2 -> out/p3/c/<NAME>/rerun/, N>2 -> rep<N>/
#   --qemu-volume V       default psl-stageb-qemu (frozen model of qemu/MODEL_VERSION)
#   --modules FILE        default out/drivers/stock/modules.list
#   --out-root DIR        run directories below DIR (below out/) instead of out/p3/c
#   --payload-root DIR    default out/p3/a/payload
#   --append STR          extra kernel command line (NOT used for the P3 runs: c boots with the
#                         command line of (a); no cma=64M needed, see above)
#   --timeout S           QEMU wall-clock limit (default 900)
#   --device-props P      extra vivian-ep properties (B8 runs only; the P3 names take theirs
#                         from the table below)
#   --log-prefix P        log name prefix (default p3-c-run): logs/<P>-<NAME>[-rep<N>].log
#   --extract-only        no boot: redo post-processing from the existing log
#
# Deterministic recipe: run-stock.sh --icount (-icount shift=0,sleep=off -smp 1 -seed 42 -rtc
# base=2026-01-01T00:00:00,clock=vm, virt-copro-smp1.dtb or the generated topology-2 DTB,
# norandmaps) + fixed initramfs (SOURCE_DATE_EPOCH). Modules are snapshotted content-addressed
# in out/p3/c/.ko/<sha256>/ (reproducible initramfs, immune to concurrent rebuilds).
# Run dir: serial.log, <NAME>.transcript, ut-results.py extract files, run.args, modules.list,
# inputs.txt, qemu.txt, model.txt, kernel.txt (problem-line scan). Initramfs deleted afterwards
# (it contains the stock signed rpmsg modules and, for scenario-vendor, stock bionic files).
# Exit: the bring-up runner's status (0 = psl-init: done, no panic), 2 usage.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=../../../env.sh
source "$S/env.sh"

main() {
REP=1 QVOL=psl-stageb-qemu MODS="" PROOT="" APPEND="" TMO=900 LPFX="" XONLY=0 SENSOR=${SENSOR:-0}
TSYNC=${TSYNC:-0} DEVPROPS=""
OROOT_OPT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --rep) REP=$2; shift 2 ;;
    --qemu-volume) QVOL=$2; shift 2 ;;
    --modules) MODS=$2; shift 2 ;;
    --out-root) OROOT_OPT=$2; shift 2 ;;
    --payload-root) PROOT=$2; shift 2 ;;
    --append) APPEND="${APPEND:+$APPEND }$2"; shift 2 ;;
    --timeout) TMO=$2; shift 2 ;;
    --device-props) DEVPROPS="${DEVPROPS:+$DEVPROPS,}$2"; shift 2 ;;
    --log-prefix) LPFX=$2; shift 2 ;;
    --extract-only) XONLY=1; shift ;;
    -h|--help) sed -n '3,/^set -euo/{/^set -euo/!p;}' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*) echo "run-c.sh: unknown option $1" >&2; exit 2 ;;
    *) break ;;
  esac
done
[ $# = 1 ] || { echo "usage: run-c.sh [options] NAME (--help)" >&2; exit 2; }
NAME=$1
P=$(cd "${PROOT:-$OUT_DIR/p3/a/payload}" && pwd)
UT="psl.ut.wait=30" EXTRA=()
case "$NAME" in
  scenario-static)        PL=$P/scenario; UT+=" psl.ut.variant=static psl.ut.strace=1" ;;
  scenario-dl|scenario-dlopen)
                          NAME=scenario-dl; PL=$P/scenario; UT+=" psl.ut.variant=dl psl.ut.strace=1" ;;
  scenario-vendor)        PL=$P/scenario-vendor; UT+=" psl.ut.variant=vendor psl.ut.strace=1" ;;
  scenario-vendor-sysext) PL=$P/scenario-vendor-sysext; UT+=" psl.ut.variant=vendor psl.ut.strace=1" ;;
  scenario-static-topo2)  PL=$P/scenario; UT+=" psl.ut.variant=static psl.ut.strace=1"; EXTRA+=(--topo 2) ;;
  abi-common)             PL=$P/abi-common ;;
  abi-disruptive)         PL=$P/abi-common; UT+=" psl.ut.abi=--disruptive" ;;
  abi-exhaustive)         PL=$P/abi-lr19; UT+=" psl.ut.abi=--exhaustive" ;;
  cli)                    PL=$P/cli-ref; UT+=" psl.ut.cli_timeout=60"; EXTRA+=(--device-props pose-producer=on) ;;
  abi)                    PL=$P/abi ;;
  abi-notraps)            PL=$P/abi; UT+=" psl.ut.abi=--no-traps" ;;
  dtcheck|stack)          PL="" ;;
  sensor-load)            PL=""; SENSOR=1 ;;
  sensor-abi)             PL=$OUT_DIR/userspace/payload/b8; SENSOR=1 ;;
  sensor-smoke)           PL=$OUT_DIR/b8/sensor-smoke/payload; SENSOR=1 ;;
  sensor-cycle)           PL=""; SENSOR=1 ;;
  sensor-timer)           PL=$OUT_DIR/userspace/payload/b8; SENSOR=1; UT+=" psl.ut.sensor=--only,s16,--timer"
                          EXTRA+=(--device-props "${DEVPROPS:+$DEVPROPS,}sensor-run=timer"); DEVPROPS="" ;;
  cli-imu|cli-timesync|tsync-abi)
                          PL=""; SENSOR=1; [ "$NAME" = cli-imu ] || TSYNC=1 ;;
  *) die "unknown run name $NAME (see --help)" ;;
esac
# B8 opt-in: sensor modules, own output root and log prefix (the P3 results stay untouched)
OROOT=$OUT_DIR/p3/c MLIST=modules.list
if [ "$SENSOR" = 1 ]; then OROOT=$OUT_DIR/b8/c; MLIST=modules-sensor.list; LPFX=${LPFX:-b8-c}; fi
LPFX=${LPFX:-p3-c-run}
if [ -n "$OROOT_OPT" ]; then
  mkdir -p "$OROOT_OPT"; OROOT=$(cd "$OROOT_OPT" && pwd)
  case "$OROOT/" in "$OUT_DIR"/*) ;; *) die "--out-root must be below $OUT_DIR" ;; esac
fi
LOGN="$LPFX-$NAME"
OUTD=$OROOT/$NAME
case "$REP" in 1) ;; 2) OUTD=$OUTD/rerun; LOGN="$LOGN-rep2" ;; *) OUTD=$OUTD/rep$REP; LOGN="$LOGN-rep$REP" ;; esac
# opt-in B8 time sync (TSYNC=1 in the environment): + psl_time_sync.ko, counter at 19.2 MHz
# (with SENSOR=1 as well: modules-b8.list = sensor list + psl_time_sync.ko, the B8 matrix)
[ "$TSYNC" != 1 ] || [ "$SENSOR" != 1 ] || MLIST=modules-b8.list
[ -n "$MODS" ] || [ "$TSYNC" != 1 ] || [ "$SENSOR" = 1 ] || MODS=$OUT_DIR/drivers/stock/modules.tsync.list
MODS=${MODS:-$OUT_DIR/drivers/stock/$MLIST}
[ -f "$MODS" ] || die "module list $MODS missing (drivers/build.sh stock)"
WORK=$OUTD/.work

if [ "$XONLY" = 1 ]; then
  mkdir -p "$WORK"; postproc; rm -rf "$WORK"; cat "$OUTD/summary.txt" >&2 2>/dev/null || true; return 0
fi
mkdir -p "$OUTD"
find "$OUTD" -mindepth 1 -maxdepth 1 ! -name 'rep[0-9]*' ! -name rerun -exec rm -rf {} +
mkdir -p "$WORK"
if [ "$NAME" = dtcheck ]; then   # composed payload: own run.sh + the common helpers
  PL=$WORK/payload; mkdir -p "$PL"
  cp "$HERE/payloads/c-dtcheck/run.sh" "$PL/run.sh"; cp "$P/scenario/common.sh" "$PL/common.sh"
elif [ "$NAME" = sensor-cycle ]; then   # the b8 payload + sns-hold + its own run.sh
  [ -x "$OUT_DIR/b8/sensor-cycle/bin/sns-hold" ] || die "run drivers/test/p3/payloads/sensor-cycle/build.sh first"
  PL=$WORK/payload; mkdir -p "$PL"; cp -a "$OUT_DIR/userspace/payload/b8/." "$PL/"
  cp "$HERE/payloads/sensor-cycle/run.sh" "$PL/run.sh"
  cp "$OUT_DIR/b8/sensor-cycle/bin/sns-hold" "$PL/bin/"
elif [ "$NAME" = cli-imu ] || [ "$NAME" = cli-timesync ] || [ "$NAME" = tsync-abi ]; then
  PL=$WORK/payload; mkdir -p "$PL"; cp -a "$OUT_DIR/userspace/payload/b8/." "$PL/"
  cp "$HERE/payloads/$NAME/run.sh" "$PL/run.sh"
  if [ "$NAME" = tsync-abi ]; then
    [ -x "$OUT_DIR/b8/tsync/bin/tsync-abi" ] || die "run userspace/build.sh --tsync-tests first"
    cp "$OUT_DIR/b8/tsync/bin/tsync-abi" "$PL/bin/"
  fi
elif [ "$NAME" = sensor-load ]; then
  PL=$WORK/payload; mkdir -p "$PL"; cp -a "$P/scenario/." "$PL/"
  cp "$HERE/payloads/sensor-load/run.sh" "$PL/run.sh"
elif [ "$NAME" = stack ]; then
  PL=$WORK/payload; mkdir -p "$PL"; cp -a "$P/scenario/." "$PL/"
  cp "$HERE/payloads/stack/run.sh" "$PL/run.sh"
  cp "$P/abi/bin/abi-tests" "$P/cli-ref/bin/copro-cli" "$PL/bin/"
  TMO=2400
fi
[ -f "$PL/run.sh" ] || die "payload $PL missing"

# module snapshot: /stageb/... modules content-addressed, /fwfs (signed stock) kept by path
KOSTORE=$OROOT/.ko
mkdir -p "$KOSTORE"
{
  echo "# $LOGN: snapshot of $(echo "$MODS" | sed "s#^$S/##") taken $(date -u +%FT%TZ)"
  grep -Ev '^[[:space:]]*(#|$)' "$MODS" | while read -r ko rest; do
    case "$ko" in
      /stageb/*)
        h=$S/${ko#/stageb/}; [ -f "$h" ] || die "module $ko missing"
        b=$(basename "$ko"); sha=$(shasum -a 256 "$h" | cut -c1-64)
        if [ ! -f "$KOSTORE/$sha/$b" ]; then
          mkdir -p "$KOSTORE/$sha"; cp "$h" "$KOSTORE/$sha/.$b.$$"; mv -f "$KOSTORE/$sha/.$b.$$" "$KOSTORE/$sha/$b"
        fi
        echo "/stageb/${KOSTORE#"$S"/}/$sha/$b${rest:+ $rest}" ;;
      /fwfs/*) echo "$ko${rest:+ $rest}" ;;
      *) die "unexpected module path $ko" ;;
    esac
  done
} > "$OUTD/modules.list"
grep -q '/fwfs/.*copro\|msm_pcie\|ipc_logging' "$OUTD/modules.list" && die "config c must not load stock copro modules or stubs"
{
  echo "# inputs of $LOGN ($(date -u +%FT%TZ))"
  echo "name=$NAME rep=$REP qemu_volume=$QVOL payload=${PL#"$S"/}"
  echo "kernel=stock GKI /fw/boot/boot/kernel sha256 $(shasum -a 256 "$PSL_BOOT_DIR/boot/kernel" | cut -c1-64)"
  echo "## modules (load order; /fwfs = signed stock, sha256 of the clean-room ones)"
  grep -v '^#' "$OUTD/modules.list" | while read -r ko rest; do
    case "$ko" in /stageb/*) echo "$(shasum -a 256 "$S/${ko#/stageb/}" | cut -c1-64)  $(basename "$ko")" ;; *) echo "stock  $ko" ;; esac
  done
  echo "## payload files (sha256)"
  (cd "$PL" && find . -type f | LC_ALL=C sort | xargs shasum -a 256)
} > "$OUTD/inputs.txt"

args=(--log "$LOGN" --workdir "$WORK" --modules "$OUTD/modules.list" --payload "$PL"
      --transcript "$OUTD/$NAME.transcript" --qemu-volume "$QVOL" --append "$UT${APPEND:+ $APPEND}"
      --timeout "$TMO" --icount ${EXTRA[@]+"${EXTRA[@]}"})
[ "$TSYNC" != 1 ] || args+=(--cntfrq 19200000)
[ -z "$DEVPROPS" ] || args+=(--device-props "$DEVPROPS")
printf '%q ' bash stock/bringup/run-stock.sh "${args[@]}" | sed "s#$S/##g" > "$OUTD/run.args"; echo >> "$OUTD/run.args"
log "run-c: $LOGN -> ${OUTD#"$S"/}"
set +e
(cd "$STAGEB_DIR" && bash stock/bringup/run-stock.sh "${args[@]}")
rc=$?
set -e
echo "runner exit status: $rc" >> "$OUTD/run.args"
postproc
rm -rf "$WORK"
cat "$OUTD/summary.txt" >&2 2>/dev/null || true
return "$rc"
}

postproc() {
LOGF=$LOG_DIR/$LOGN.log
[ -f "$LOGF" ] || { log "WARNING: no $LOGF"; return 0; }
python3 -I "$S/difftest/native/ut-results.py" extract "$LOGF" "$OUTD" > "$OUTD/extract.txt" 2>&1 ||
  log "WARNING: ut-results extract reported problems (see $OUTD/summary.txt)"
cp "$LOGF" "$OUTD/serial.log"
sed -n 's/^# qemu: //p' "$OUTD/serial.log" > "$OUTD/qemu.txt"
{
  echo "overlay tree sha256 $(cd "$S/qemu/overlay" && find . -type f | LC_ALL=C sort | xargs shasum -a 256 | shasum -a 256 | cut -c1-64)"
  [ -f "$S/qemu/MODEL_VERSION" ] && sed 's/^/MODEL_VERSION: /' "$S/qemu/MODEL_VERSION"
} > "$OUTD/model.txt"
{
  echo "# kernel problem scan of $LOGN"
  grep -anE 'BUG:|WARNING:|KASAN|UBSAN|Oops|Call trace|Kernel panic|refcount_t|list_add corruption|list_del corruption|disagrees about version|Unknown symbol|module verification failed|psl_[a-z_]+[^-].*(error|fail|timed? ?out)|copro_[a-z_]+:' "$LOGF" |
    grep -av -e '^[0-9]*:<[0-9]>' -e 'kick errors 0)' || true
  # expected, identical on (a) and (b): the rpmsg bus prints "idr_alloc failed: -28" for abi
  # lr08's deliberate address conflict
} > "$OUTD/kernel.txt"
echo "kernel problem lines: $(($(wc -l < "$OUTD/kernel.txt") - 1))" >> "$OUTD/summary.txt"
}

main "$@"; exit $?   # one line: parsed completely before main runs
