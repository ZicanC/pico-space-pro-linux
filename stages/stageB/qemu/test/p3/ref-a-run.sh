#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# ref-a-run.sh - one run of the frozen P3 reference for configuration (a): stock GKI kernel +
# 13 stock copro modules + psl_copro_testctl.ko + vivian-ep, under the determinism recipe
# (docs/p3-reference.md). Owner: ref-a.
#
#   [QEMU_VOLUME=psl-stageb-qemu] qemu/test/p3/ref-a-run.sh NAME [REP]
#
# NAME  payload / variant / machine                                     (all: icount unless noted)
#   scenario-static        15-step scenario, driver-native-static (pico-copro linked in), strace on
#   scenario-dl            same, driver-native-dl + dlopen libpicocopro.so
#   scenario-vendor        same, bionic driver-native + vendor literpc.so / lite_queue.so
#   abi                    userspace/abi-tests, stock-safe subset (default arguments: the panic
#                          traps lr15/lq20 skip on the stock stack; no --disruptive/--exhaustive)
#   abi-common             (p3-ab) payload abi-common: abi-tests --no-traps, then echo __END__
#                          (N17 cut); the same payload and command line as configuration (b)
#   scenario-vendor-sysext (fix V13) scenario-vendor with the system_ext builds of literpc.so /
#                          lite_queue.so (qemu/test/p3/build-sysext-payload.sh)
#   abi-disruptive         (fix V2) abi-common + psl.ut.abi=--disruptive (lr16 PCI remove/rescan)
#   abi-exhaustive         (fix V2) payload abi-lr19 (abi-common + ulimit -n 4096) +
#                          psl.ut.abi=--exhaustive (lr19 address-pool exhaustion)
#   cli                    copro-cli domains / lookup brpc_tracking_svr / lq-info SlamDataQueue /
#                          pose 50 / lq-info SlamDataQueue, + echo __END__; pose-producer=on
#   scenario-static-topo2  scenario-static with the endpoint behind root port + switch (topology 2,
#                          raw iATU fidelity: BARs in the 32-bit window)
#   accept-smp1-icount     = scenario-static (14.3 acceptance mode 1; reuse scenario-static)
#   accept-smp2-icount     scenario-static, -smp 2 with -icount shift=0,sleep=off -seed 42 -rtc
#   accept-smp2-noicount   scenario-static, -smp 2 without icount (MTTCG, wall clock)
# REP   1 (default): run dir out/p3/a/<NAME>/ ; 2: out/p3/a/<NAME>/rerun/ (determinism check)
# LOG_PREFIX  bring-up log name prefix (default p3-ref-a; p3-ab uses p3-ab-a)
#
# Run dir (difftest/compare.sh layout): serial.log, <NAME>.transcript, the extracted payload
# sections (driver.out, driver.err, driver.rc, strace.raw, strace.norm, abi.results, cli.txt,
# env.txt, summary.txt, ...), run.args, qemu.txt (binary sha256 + build time), model.txt
# (overlay tree sha256 + qemu/MODEL_VERSION when present). The bring-up log stays in
# logs/p3-ref-a-<NAME>[-r2].log; work files (initramfs with stock modules) in out/p3/a/work/,
# the initramfs is deleted after the run.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../../env.sh"
NAME=${1:?usage: ref-a-run.sh NAME [REP]}
REP=${2:-1}
VOL=${QEMU_VOLUME:-psl-stageb-qemu}
A=$OUT_DIR/p3/a
P=$A/payload
LP=${LOG_PREFIX:-p3-ref-a}
case "$REP" in 1) RD=$A/$NAME; LOGN=$LP-$NAME ;; 2) RD=$A/$NAME/rerun; LOGN=$LP-$NAME-r2 ;;
  *) die "REP must be 1 or 2" ;; esac
UT="psl.ut.wait=30"
ICOUNT=(--icount)
EXTRA=()
case "$NAME" in
  scenario-static|accept-smp1-icount) PL=$P/scenario; UT+=" psl.ut.variant=static psl.ut.strace=1" ;;
  scenario-dl)       PL=$P/scenario; UT+=" psl.ut.variant=dl psl.ut.strace=1" ;;
  scenario-vendor)   PL=$P/scenario-vendor; UT+=" psl.ut.variant=vendor psl.ut.strace=1" ;;
  scenario-vendor-sysext) PL=$P/scenario-vendor-sysext; UT+=" psl.ut.variant=vendor psl.ut.strace=1" ;;
  abi)               PL=$P/abi ;;
  abi-common)        PL=$P/abi-common ;;
  abi-disruptive)    PL=$P/abi-common; UT+=" psl.ut.abi=--disruptive" ;;
  abi-exhaustive)    PL=$P/abi-lr19; UT+=" psl.ut.abi=--exhaustive" ;;
  cli)               PL=$P/cli-ref; UT+=" psl.ut.cli_timeout=60"; EXTRA+=(--device-props pose-producer=on) ;;
  scenario-static-topo2) PL=$P/scenario; UT+=" psl.ut.variant=static psl.ut.strace=1"; EXTRA+=(--topo 2) ;;
  accept-smp2-icount) PL=$P/scenario; UT+=" psl.ut.variant=static psl.ut.strace=1 norandmaps"
                     ICOUNT=(--smp 2 --extra-qemu "-icount shift=0,sleep=off -seed 42 -rtc base=2026-01-01T00:00:00,clock=vm") ;;
  accept-smp2-noicount) PL=$P/scenario; UT+=" psl.ut.variant=static psl.ut.strace=1 norandmaps"
                     ICOUNT=(--smp 2) ;;
  *) die "unknown NAME $NAME (see the header)" ;;
esac
[ -f "$PL/run.sh" ] || die "payload $PL missing (docs/p3-reference.md: snapshot / build-p3-payload.sh)"
WORK=$A/work/$NAME-r$REP
rm -rf "$RD.tmp" "$WORK"
mkdir -p "$WORK"
if [ "$REP" = 1 ] && [ -d "$RD" ]; then
  # keep an existing rerun/ while replacing rep 1
  [ -d "$RD/rerun" ] && mv "$RD/rerun" "$A/.rerun-$NAME.$$"
  rm -rf "$RD"
fi
rm -rf "$RD"; mkdir -p "$RD"
[ -d "$A/.rerun-$NAME.$$" ] && mv "$A/.rerun-$NAME.$$" "$RD/rerun"
TR=$RD/$NAME.transcript
args=(--log "$LOGN" --workdir "$WORK" --modules "$P/modules-a.list" --payload "$PL"
      --transcript "$TR" --qemu-volume "$VOL" --append "$UT" --timeout 900
      "${ICOUNT[@]}" ${EXTRA[@]+"${EXTRA[@]}"})
printf '%q ' bash stock/bringup/run-stock.sh "${args[@]}" > "$RD/run.args"; echo >> "$RD/run.args"
set +e
(cd "$STAGEB_DIR" && bash stock/bringup/run-stock.sh "${args[@]}")
rc=$?
set -e
echo "runner exit status: $rc" >> "$RD/run.args"
cp "$LOG_DIR/$LOGN.log" "$RD/serial.log"
python3 -I "$STAGEB_DIR/difftest/native/ut-results.py" extract "$LOG_DIR/$LOGN.log" "$RD" > "$RD/extract.txt" 2>&1 || true
sed -n 's/^# qemu: //p' "$RD/serial.log" > "$RD/qemu.txt"
{
  echo "overlay tree sha256 $(cd "$STAGEB_DIR/qemu/overlay" && find . -type f | LC_ALL=C sort | xargs shasum -a 256 | shasum -a 256 | cut -c1-64)"
  [ -f "$STAGEB_DIR/qemu/MODEL_VERSION" ] && sed 's/^/MODEL_VERSION: /' "$STAGEB_DIR/qemu/MODEL_VERSION"
  echo "payload snapshot sha256 $(shasum -a 256 "$A/payload.sha256" | cut -c1-64) (out/p3/a/payload.sha256)"
  [ "$NAME" != abi-exhaustive ] || echo "payload abi-lr19 sha256 $(shasum -a 256 "$A/payload-abi-lr19.sha256" | cut -c1-64) (out/p3/a/payload-abi-lr19.sha256)"
  case "$NAME" in
    abi-common|abi-disruptive) echo "payload abi-common sha256 $(shasum -a 256 "$A/payload-abi-common.sha256" | cut -c1-64) (out/p3/a/payload-abi-common.sha256)" ;;
  esac
} > "$RD/model.txt"
rm -f "$WORK/initramfs.cpio.gz"
exit "$rc"
