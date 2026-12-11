#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# run-b.sh - P3 configuration (b): mainline 6.12.58-stageb kernel + the clean-room drivers
# (out/drivers/mainline/<variant>/modules.list) + vivian-ep, one userspace payload, one boot.
# Produces a self-contained run directory (layout understood by difftest/compare.sh).
#
#   drivers/test/p3/run-b.sh [options] NAME
#
# NAME selects payload and knobs (same names as the configuration (a) reference runs):
#   scenario-static        out/userspace/payload/scenario, psl.ut.variant=static, strace on
#   scenario-dl            same, psl.ut.variant=dl      (driver-native-dl + libpicocopro.so);
#                          alias scenario-dlopen
#   scenario-vendor        same + out/bionic/root as /payload/bionic, psl.ut.variant=vendor
#                          (driver-native-bionic + the vendor literpc.so / lite_queue.so)
#   scenario-static-topo2  scenario-static on topology 2 (root port + switch, 04:00.0)
#   abi                    out/userspace/payload/abi, default arguments (traps run on our stack)
#   abi-notraps            abi with psl.ut.abi=--no-traps (the stock-safe case set of (a))
#   abi-common             PAYLOAD_ROOT/abi-common (p3-ab: abi-tests --no-traps, then echo __END__
#                          for the N17 cut; same payload and command line as (a)'s abi-common)
#   abi-full               abi with psl.ut.abi=--disruptive,--exhaustive (lr16 PCI remove /
#                          rescan, lr19 address pool exhaustion)
#   cli                    PAYLOAD_ROOT/cli-ref when present (ref-a: domains, lookup, lq-info
#                          SlamDataQueue, pose 50, lq-info, echo __END__; psl.ut.cli_timeout=60),
#                          else out/userspace/payload/cli with psl.ut.pose=1; pose-producer=on
#   stack                  life-cycle payload drivers/test/p3/payloads/stack (scenario run, module
#                          unload/reload, other load order, partial reloads, PCI unbind/bind with
#                          held files, remove/rescan, abi-tests --disruptive --exhaustive with
#                          ulimit -n 4096, kmemleak / DMA-API / lockdep / kernel log checks);
#                          p3b.cycles=N on --append (default 3)
#   abi-lr19               abi-tests lr19 alone, ulimit -n 4096, --timeout 1800 (debug kernel),
#                          then kmemleak / DMA-API / lockdep reports
#   cli-pose               copro-cli pose 3 WITH start (createDataChannel + START), pose-producer=on
#   NAME:PAYLOAD           any other name with an explicit payload directory (testing)
#
# Options:
#   --variant base|debug   kernel / module variant (default base)
#   --rep N                repetition: 1 -> out/p3/b/<NAME>/, 2 -> out/p3/b/<NAME>/rerun/ (as in
#                          out/p3/a), N>2 -> out/p3/b/<NAME>/rep<N>/
#   --out DIR              run directory instead (below out/)
#   --qemu-volume V        QEMU build volume (default psl-stageb-qemu = the frozen P3 model of
#                          qemu/MODEL_VERSION, 2de87fcf; the development runs used the agent's
#                          frozen clone psl-stageb-qemu-b of the P1 model 5bb95c70)
#   --modules FILE         module list (default out/drivers/mainline/<variant>/modules.list)
#   --append STR           extra kernel command line (repeatable)
#   --device-props P       extra vivian-ep properties
#   --wait S               psl.ut.wait (default 30)
#   --timeout S            QEMU timeout (default: base 900, debug 2400)
#   --payload-root DIR     take the payloads from DIR/{scenario,abi,cli}[/] and, when present,
#                          DIR/scenario-vendor (already holding bionic/) instead of
#                          out/userspace/payload (+ out/bionic/root); e.g. out/p3/a/payload so
#                          that (a) and (b) boot byte-identical payloads
#   --keep-initramfs       keep the initramfs (default: deleted after the run)
#   --log-prefix P         bring-up log name prefix (default p3-bringup-b; p3-ab uses p3-ab-b)
#   --extract-only         no boot: redo the run-directory post-processing from the existing
#                          logs/<log name>.log (same NAME / --variant / --rep)
#
# Deterministic recipe always: --icount (-icount shift=0,sleep=off -smp 1 -seed 42 -rtc
# base=2026-01-01T00:00:00,clock=vm, norandmaps) + fixed initramfs (SOURCE_DATE_EPOCH) +
# cma=64M (QEMU built-in DT has no memory-region; the LiteQueue AP instance needs 16 MiB CMA).
#
# Run directory: serial.log (copy of logs/<prefix>-<NAME>[-<variant>][-rep<N>].log),
# <NAME>.transcript, the difftest/native/ut-results.py extract files (summary.txt, driver.out,
# strace.norm, abi.results, cli.txt, ...), modules.list, inputs.txt (sha256 of every module
# and payload file, QEMU binary, kernel), kernel.txt (dmesg-class problem scan).
# Exit: the bring-up runner's status (0 = psl-init: done, no panic), 2 usage.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=../../../env.sh
source "$S/env.sh"

# The whole script is one function, parsed completely before it runs: editing this file while
# a (long) run is in flight must not change the running instance.
main() {
VARIANT=base REP=1 OUTD="" QVOL=psl-stageb-qemu MODS="" APPEND="" DEVPROPS="" WAIT=30 TMO=""
KEEP=0 PROOT="" XONLY=0 LPFX=p3-bringup-b
while [ $# -gt 0 ]; do
  case "$1" in
    --variant) VARIANT=$2; shift 2 ;;
    --rep) REP=$2; shift 2 ;;
    --out) OUTD=$2; shift 2 ;;
    --qemu-volume) QVOL=$2; shift 2 ;;
    --modules) MODS=$2; shift 2 ;;
    --append) APPEND="${APPEND:+$APPEND }$2"; shift 2 ;;
    --device-props) DEVPROPS="${DEVPROPS:+$DEVPROPS,}$2"; shift 2 ;;
    --wait) WAIT=$2; shift 2 ;;
    --timeout) TMO=$2; shift 2 ;;
    --keep-initramfs) KEEP=1; shift ;;
    --log-prefix) LPFX=$2; shift 2 ;;
    --payload-root) PROOT=$2; shift 2 ;;
    --extract-only) XONLY=1; shift ;;
    -h|--help) sed -n '3,/^set -euo/{/^set -euo/!p;}' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*) echo "run-b.sh: unknown option $1" >&2; exit 2 ;;
    *) break ;;
  esac
done
[ $# = 1 ] || { echo "usage: run-b.sh [options] NAME (--help)" >&2; exit 2; }
NAME=$1
case "$VARIANT" in base|debug) ;; *) die "--variant base|debug" ;; esac

UP=${PROOT:-$OUT_DIR/userspace/payload}
UP=$(cd "$UP" && pwd)
PAYLOAD="" UT="" TOPO=0 BIONIC=0 COMPOSE=""
case "$NAME" in
  scenario-static)        PAYLOAD=$UP/scenario; UT="psl.ut.variant=static psl.ut.strace=1" ;;
  scenario-dl|scenario-dlopen)
                          NAME=scenario-dl; PAYLOAD=$UP/scenario; UT="psl.ut.variant=dl psl.ut.strace=1" ;;
  scenario-vendor)        PAYLOAD=$UP/scenario; UT="psl.ut.variant=vendor psl.ut.strace=1"; BIONIC=1
                          if [ -x "$UP/scenario-vendor/bionic/run-vendor-driver.sh" ]; then PAYLOAD=$UP/scenario-vendor; BIONIC=0; fi ;;
  scenario-static-topo2)  PAYLOAD=$UP/scenario; UT="psl.ut.variant=static psl.ut.strace=1"; TOPO=2 ;;
  scenario-vendor-sysext) PAYLOAD=$UP/scenario-vendor-sysext; UT="psl.ut.variant=vendor psl.ut.strace=1" ;;
  abi)                    PAYLOAD=$UP/abi ;;
  abi-full)               PAYLOAD=$UP/abi; UT="psl.ut.abi=--disruptive,--exhaustive" ;;
  abi-notraps)            PAYLOAD=$UP/abi; UT="psl.ut.abi=--no-traps" ;;
  abi-common)             PAYLOAD=$UP/abi-common ;;
  abi-disruptive)         PAYLOAD=$UP/abi-common; UT="psl.ut.abi=--disruptive" ;;
  abi-exhaustive)         PAYLOAD=$UP/abi-lr19; UT="psl.ut.abi=--exhaustive" ;;
  cli)                    PAYLOAD=$UP/cli; UT="psl.ut.pose=1"; DEVPROPS="${DEVPROPS:+$DEVPROPS,}pose-producer=on"
                          # ref-a's reference cli payload (domains, lookup, lq-info, pose 50, __END__)
                          if [ -f "$UP/cli-ref/run.sh" ]; then PAYLOAD=$UP/cli-ref; UT="psl.ut.cli_timeout=60"; fi ;;
  stack)                  PAYLOAD=$UP/scenario; COMPOSE=stack ;;
  abi-lr19)               PAYLOAD=$UP/abi; COMPOSE=abi-lr19 ;;
  cli-pose)               PAYLOAD=$UP/cli; COMPOSE=cli-pose; DEVPROPS="${DEVPROPS:+$DEVPROPS,}pose-producer=on" ;;
  *:*)                    PAYLOAD=${NAME#*:}; NAME=${NAME%%:*} ;;
  *) die "unknown run name $NAME (see --help)" ;;
esac
[ -f "$PAYLOAD/run.sh" ] || die "payload $PAYLOAD missing (userspace/build.sh)"
[ "$BIONIC" = 0 ] || [ -x "$OUT_DIR/bionic/root/run-vendor-driver.sh" ] || die "out/bionic/root missing (userspace/bionic/build-root.sh)"

SUFFIX=""
[ "$VARIANT" = base ] || SUFFIX="-$VARIANT"
LOGN="$LPFX-$NAME$SUFFIX"
[ "$REP" = 1 ] || LOGN="$LOGN-rep$REP"
if [ -z "$OUTD" ]; then
  OUTD=$OUT_DIR/p3/b/$NAME$SUFFIX
  case "$REP" in 1) ;; 2) OUTD=$OUTD/rerun ;; *) OUTD=$OUTD/rep$REP ;; esac
fi
case "$(cd "$(dirname "$OUTD")" 2>/dev/null && pwd || dirname "$OUTD")/" in "$OUT_DIR"/*) ;; *) die "--out must be below $OUT_DIR" ;; esac
MODS=${MODS:-$OUT_DIR/drivers/mainline/$VARIANT/modules.list}
[ -f "$MODS" ] || die "module list $MODS missing (drivers/build.sh mainline${SUFFIX:+ with DEBUG=1})"
[ -n "$TMO" ] || { [ "$VARIANT" = base ] && TMO=900 || TMO=2400; }

if [ "$XONLY" = 1 ]; then
  WORK=$OUTD/.work; mkdir -p "$WORK"
  postproc
  [ "$KEEP" = 1 ] || rm -f "$WORK/initramfs.cpio.gz"
  rm -rf "$WORK/payload"
  cat "$OUTD/summary.txt" >&2 2>/dev/null || true
  return 0
fi
# fresh run directory; rerun/ and rep<N>/ below it survive a new rep 1
mkdir -p "$OUTD"
find "$OUTD" -mindepth 1 -maxdepth 1 ! -name 'rep[0-9]*' ! -name rerun -exec rm -rf {} +
WORK=$OUTD/.work
mkdir -p "$WORK"

# snapshot inputs: payload (+ bionic root) and module list, so concurrent rebuilds by other
# components cannot change this run half-way
rm -rf "$WORK/payload"; mkdir -p "$WORK/payload"
cp -a "$PAYLOAD/." "$WORK/payload/"
[ "$BIONIC" = 0 ] || { rm -rf "$WORK/payload/bionic"; cp -a "$OUT_DIR/bionic/root" "$WORK/payload/bionic"; }
if [ -n "$COMPOSE" ]; then   # own payload script + the userspace binaries it needs
  cp "$HERE/payloads/$COMPOSE/run.sh" "$WORK/payload/run.sh"
  # from the payload root (frozen snapshot under run-all), like run-c.sh, so a rebuild of
  # userspace does not change this run's initramfs
  cp "$UP/abi/bin/abi-tests" "$UP/cli/bin/copro-cli" "$WORK/payload/bin/"
fi
grep -Ev '^[[:space:]]*(#|$)' "$MODS" > "$WORK/modules.list.src"
# content-addressed module snapshot (out/p3/b/.ko/<sha256>/<name>.ko): the initramfs report
# prints each module's source path, so repeated runs of the same build must use the same path
KOSTORE=$OUT_DIR/p3/b/.ko
mkdir -p "$KOSTORE"
: > "$OUTD/modules.list"
echo "# $LOGN: snapshot of $(echo "$MODS" | sed "s#^$S/##") taken $(date -u +%FT%TZ)" >> "$OUTD/modules.list"
while read -r ko rest; do
  h=$(echo "$ko" | sed 's#^/stageb/#'"$S"'/#')
  [ -f "$h" ] || die "module $ko missing"
  b=$(basename "$ko")
  sha=$(shasum -a 256 "$h" | cut -c1-64)
  if [ ! -f "$KOSTORE/$sha/$b" ]; then
    mkdir -p "$KOSTORE/$sha"; cp "$h" "$KOSTORE/$sha/.$b.$$"; mv -f "$KOSTORE/$sha/.$b.$$" "$KOSTORE/$sha/$b"
  fi
  echo "/stageb/${KOSTORE#"$S"/}/$sha/$b${rest:+ $rest}" >> "$OUTD/modules.list"
done < "$WORK/modules.list.src"
{
  echo "# inputs of $LOGN ($(date -u +%FT%TZ))"
  echo "name=$NAME variant=$VARIANT rep=$REP topo=$TOPO qemu_volume=$QVOL"
  echo "kernel_image_sha256=$(shasum -a 256 "$OUT_DIR/kernel/$VARIANT/Image" | cut -d' ' -f1)"
  echo "payload_src=${PAYLOAD#"$S"/} bionic_root=$([ "$BIONIC" = 1 ] && echo out/bionic/root || echo no)"
  echo "## modules (load order, sha256)"
  grep -v '^#' "$OUTD/modules.list" | sed 's#^/stageb/#'"$S"'/#' | while read -r ko rest; do echo "$(shasum -a 256 "$ko" | cut -c1-64)  $(basename "$ko")"; done
  echo "## payload files (sha256)"
  (cd "$WORK/payload" && find . -type f | LC_ALL=C sort | xargs shasum -a 256)
} > "$OUTD/inputs.txt"

ut="psl.ut.wait=$WAIT${UT:+ $UT}"
args=(--variant "$VARIANT" --icount --log "$LOGN" --payload "$WORK/payload" --workdir "$WORK"
      --transcript "$OUTD/$NAME.transcript" --modules "$OUTD/modules.list" --qemu-volume "$QVOL"
      --timeout "$TMO" --topo "$TOPO" --append "cma=64M $ut${APPEND:+ $APPEND}")
[ -z "$DEVPROPS" ] || args+=(--device-props "$DEVPROPS")
log "run-b: $LOGN -> ${OUTD#"$S"/}"
set +e
bash "$S/stock/bringup/run-mainline.sh" "${args[@]}"
rc=$?
set -e
postproc
# initramfs of the vendor variant holds stock bionic files: out/ only; delete unless asked
[ "$KEEP" = 1 ] || rm -f "$WORK/initramfs.cpio.gz"
rm -rf "$WORK/payload"
cat "$OUTD/summary.txt" >&2 2>/dev/null || true
return "$rc"
}

# postproc: results of logs/$LOGN.log into $OUTD (uses LOGN OUTD WORK S LOG_DIR)
postproc() {
LOGF=$LOG_DIR/$LOGN.log
if [ -f "$LOGF" ]; then
  python3 -I "$S/difftest/native/ut-results.py" extract "$LOGF" "$OUTD" > "$WORK/extract.txt" 2>&1 ||
    log "WARNING: ut-results extract reported problems (see $OUTD/summary.txt)"
  cp "$LOGF" "$OUTD/serial.log"
  # kernel problem scan (KASAN / lockdep / kmemleak / DMA-API / UBSAN / WARN / BUG / Oops)
  {
    echo "# kernel problem scan of $LOGN"
    grep -anE 'BUG:|WARNING:|KASAN|UBSAN|kmemleak: [1-9]|possible circular|inconsistent lock|lockdep|DMA-API|Oops|Call trace|Kernel panic|refcount_t|list_add corruption|list_del corruption|unreferenced object|psl_[a-z_]+[^-].*(error|fail|timed? ?out)' "$LOGF" |
      grep -avE 'RCU lockdep checking is enabled|DMA-API: debugging enabled|kmemleak: Kernel memory leak detector initialized|kmemleak: Automatic memory scanning thread started|kick errors 0\)|DMA-API: preallocated [0-9]+ debug entries|p3b: PASS ' || true
    # expected and identical on the stock stack (logs/p1-userspace-a-abi.log): the rpmsg bus
    # prints "idr_alloc failed: -28" for abi lr08's deliberate address conflict
  } > "$OUTD/kernel.txt"
  echo "kernel problem lines: $(($(wc -l < "$OUTD/kernel.txt") - 1))" >> "$OUTD/summary.txt"
  grep -a -m1 -E '^(p3b: RESULT|cli-pose: )' "$LOGF" >> "$OUTD/summary.txt" || true
fi
}

main "$@"; exit $?   # one line: parsed completely before main runs
