#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# b8-run.sh - one run of the stage B8 matrix (sensor path + time sync): the same payload, kernel
# command line and device properties on configuration a, b or c. run-all.sh steps b8-a / b8-b /
# b8-c call it; README.md section 11.
#
#   scripts/b8-run.sh CFG NAME [REP]
#
# CFG   a   stock GKI + the stock modules of the P3 reference (out/p3/a/payload/modules-a.list)
#           + stock copro_common, copro_sensor, copro_als (+ time_sync for the time-sync names)
#       b   mainline 6.12.58-stageb + the clean-room drivers (drivers/test/p3/run-b.sh)
#       c   stock GKI + the clean-room drivers, ACK route (drivers/test/p3/run-c.sh)
#       bd  as b on the debug kernel (KASAN, lockdep, kmemleak ...): later pulse schedule, not
#           compared with a
# NAME  sensor-abi     userspace/sensor-tests/sensor-abi, 34 cases, --strict-errno (TAP)
#       sensor-timer   sensor-abi s16 alone, model producer free-running (sensor-run=timer)
#       cli-imu        copro-cli-b8 imu / sensor, 8 commands (drivers/test/p3/payloads/cli-imu)
#       cli-timesync   copro-cli-b8 timesync against the model's time-sync peer: absolute part
#                      (tsync arm, T0 = B8_CLI_T0 ms) + relative part (tsync pulse, --norm)
#       tsync-abi      userspace/tsync-tests/tsync-abi phase common; the peer is armed by a
#                      scenario file (tsync on / arm / set mcu-off), T0 = B8_TS_T0 ms
#       The two time-sync names load the time-sync module and run the guest counter at 19.2 MHz
#       (--cntfrq 19200000); the sensor names use the default machine.
# REP   1 (default) -> out/b8/final/<CFG>/<NAME>/, 2 -> .../rerun/ (determinism)
#
# Environment: B8_TS_T0 (30000; bd 90000), B8_CLI_T0 (20000; bd 60000), B8_TS_COUNT (24),
#   QEMU_VOLUME (psl-stageb-qemu), B8_TIMEOUT (QEMU wall-clock limit; default 1800, bd 3000);
#   experiments: B8_OUT (result root instead of out/b8/final), B8_LOGP (log prefix instead of
#   b8-final), B8_TS_IPC_DELAY (tsync-abi: the peer's pulse-to-message delay in us, default 0)
# Output: run directory in the difftest/compare.sh layout (serial.log, <NAME>.transcript, the
#   extracted sections: sensor-tap.txt, tsync-tap.txt, cli.txt, env.txt, ..., modules.list,
#   summary.txt); bring-up log logs/b8-final-<CFG>-<NAME>[-rep2].log. Nothing below out/p3 is
#   written. The initramfs (stock modules) is deleted after the run.
# Exit: the bring-up runner's status (0 = psl-init: done, no panic), 2 usage.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../env.sh
source "$HERE/../env.sh"
S=$STAGEB_DIR
[ $# -ge 2 ] || { sed -n '3,/^set -euo/{/^set -euo/!p;}' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
CFG=$1 NAME=$2 REP=${3:-1}
VOL=${QEMU_VOLUME:-psl-stageb-qemu}
ROOT=${B8_OUT:-$OUT_DIR/b8/final}
case "$ROOT/" in "$OUT_DIR"/*) ;; *) die "B8_OUT must be an absolute path below $OUT_DIR" ;; esac
case "$CFG" in a|b|c|bd) ;; *) die "CFG must be a, b, c or bd" ;; esac
case "$REP" in 1|2) ;; *) die "REP must be 1 or 2" ;; esac
TS_T0=${B8_TS_T0:-30000} CLI_T0=${B8_CLI_T0:-20000} TS_COUNT=${B8_TS_COUNT:-24} TMO=${B8_TIMEOUT:-1800}
if [ "$CFG" = bd ]; then TS_T0=${B8_TS_T0:-90000}; CLI_T0=${B8_CLI_T0:-60000}; TMO=${B8_TIMEOUT:-3000}; fi
TS_PERIOD=1000 CNTP=52 MCU0=100000

# per-name knobs, identical on every configuration
UT="" PROPS="" TSYNC=0
case "$NAME" in
  sensor-abi)   UT="psl.ut.sensor=--strict-errno" ;;
  sensor-timer) UT="psl.ut.sensor=--only,s16,--timer"; PROPS="sensor-run=timer" ;;
  cli-imu)      ;;
  cli-timesync) TSYNC=1; UT="psl.ut.tsync_t0=$CLI_T0" ;;
  tsync-abi)    TSYNC=1
                # model scenario: peer on, absolute schedule, coproMcuOffset stepped per pulse
                # (MCU0 + k, set 400 ms before pulse k) so that "which message's value" is visible
                mkdir -p "$ROOT"
                SCEN=$ROOT/scenario-tsync-$TS_T0.txt
                {
                  echo "1000 tsync on"
                  echo "1000 tsync arm $TS_T0 $TS_PERIOD $TS_COUNT"
                  k=0
                  while [ "$k" -lt "$TS_COUNT" ]; do
                    echo "$((TS_T0 + k * TS_PERIOD - 400)) tsync set mcu-off $((MCU0 + k))"
                    k=$((k + 1))
                  done
                } | sort -n -s -k1,1 > "$SCEN.$$" && mv -f "$SCEN.$$" "$SCEN"
                # tsync-ipc-delay=0: the message leaves at the pulse (tsync-abi's k10 writes the
                # tick of "pulse - 14 ms" and needs the arrival inside the 15 ms pairing window)
                PROPS="scenario=/stageb/${SCEN#"$S"/},tsync-ipc-delay=${B8_TS_IPC_DELAY:-0}"
                UT="psl.ut.tsync=--t0,$TS_T0,--period,$TS_PERIOD,--cnt-period,$CNTP,--vclock,peer,--mcu0,$MCU0,--mcustep,1" ;;
  *) die "unknown B8 run name $NAME (sensor-abi sensor-timer cli-imu cli-timesync tsync-abi)" ;;
esac
LOGP=${B8_LOGP:-b8-final}-$CFG
RD=$ROOT/$CFG/$NAME
LOGN=$LOGP-$NAME
[ "$REP" = 1 ] || { RD=$RD/rerun; LOGN=$LOGN-rep2; }

case "$CFG" in
  b|bd)
    args=(--rep "$REP" --out "$RD" --log-prefix "$LOGP" --qemu-volume "$VOL" --timeout "$TMO")
    [ "$CFG" = b ] || args+=(--variant debug)   # log: logs/b8-final-bd-<NAME>-debug[-rep2].log
    # (sensor-timer: run-b.sh / run-c.sh set its arguments and device property themselves)
    [ -z "$UT" ] || [ "$NAME" = sensor-timer ] || args+=(--append "$UT")
    [ -z "$PROPS" ] || [ "$NAME" = sensor-timer ] || args+=(--device-props "$PROPS")
    exec env SENSOR=1 TSYNC=$TSYNC bash "$S/drivers/test/p3/run-b.sh" "${args[@]}" "$NAME"
    ;;
  c)
    mkdir -p "$ROOT/c"
    args=(--rep "$REP" --out-root "$ROOT/c" --log-prefix "$LOGP" --qemu-volume "$VOL" --timeout "$TMO")
    [ -z "$UT" ] || [ "$NAME" = sensor-timer ] || args+=(--append "$UT")
    [ -z "$PROPS" ] || [ "$NAME" = sensor-timer ] || args+=(--device-props "$PROPS")
    exec env SENSOR=1 TSYNC=$TSYNC bash "$S/drivers/test/p3/run-c.sh" "${args[@]}" "$NAME"
    ;;
esac

# ---------------------------------------------------------------- configuration a
P=$OUT_DIR/p3/a/payload
B8P=$OUT_DIR/userspace/payload/b8
[ -f "$P/modules-a.list" ] || die "$P/modules-a.list missing (frozen P3 payload)"
[ -f "$B8P/run.sh" ] || die "payload $B8P missing (userspace/build.sh)"
WORK=$ROOT/a/work/$NAME-r$REP
rm -rf "$WORK"; mkdir -p "$WORK/payload"
mkdir -p "$RD"
find "$RD" -mindepth 1 -maxdepth 1 ! -name rerun -exec rm -rf {} +
cp -a "$B8P/." "$WORK/payload/"
case "$NAME" in
  cli-imu|cli-timesync|tsync-abi) cp "$S/drivers/test/p3/payloads/$NAME/run.sh" "$WORK/payload/run.sh" ;;
esac
if [ "$NAME" = tsync-abi ]; then
  [ -x "$OUT_DIR/b8/tsync/bin/tsync-abi" ] || die "run userspace/build.sh --tsync-tests first"
  cp "$OUT_DIR/b8/tsync/bin/tsync-abi" "$WORK/payload/bin/"
fi
{
  echo "# $LOGN: out/p3/a/payload/modules-a.list + the stock B8 modules ($(date -u +%FT%TZ))"
  grep -Ev '^[[:space:]]*(#|$)' "$P/modules-a.list"
  echo /fwfs/vendor_dlkm/lib/modules/copro_common.ko
  echo /fwfs/vendor_dlkm/lib/modules/copro_sensor.ko
  echo /fwfs/vendor_dlkm/lib/modules/copro_als.ko
  [ "$TSYNC" != 1 ] || echo /fwfs/vendor_dlkm/lib/modules/time_sync.ko
} > "$RD/modules.list"
{
  echo "# inputs of $LOGN ($(date -u +%FT%TZ))"
  echo "name=$NAME rep=$REP qemu_volume=$VOL payload=${B8P#"$S"/} (+ drivers/test/p3/payloads/$NAME/run.sh)"
  echo "kernel=stock GKI /fw/boot/boot/kernel sha256 $(shasum -a 256 "$PSL_BOOT_DIR/boot/kernel" | cut -c1-64)"
  echo "## payload files (sha256)"
  (cd "$WORK/payload" && find . -type f | LC_ALL=C sort | xargs shasum -a 256)
} > "$RD/inputs.txt"
args=(--log "$LOGN" --workdir "$WORK" --modules "$RD/modules.list" --payload "$WORK/payload"
      --transcript "$RD/$NAME.transcript" --qemu-volume "$VOL" --append "psl.ut.wait=30${UT:+ $UT}"
      --timeout "$TMO" --icount)
[ "$TSYNC" != 1 ] || args+=(--cntfrq 19200000)
[ -z "$PROPS" ] || args+=(--device-props "$PROPS")
printf '%q ' bash stock/bringup/run-stock.sh "${args[@]}" | sed "s#$S/##g" > "$RD/run.args"; echo >> "$RD/run.args"
log "b8-run: $LOGN -> ${RD#"$S"/}"
set +e
(cd "$S" && bash stock/bringup/run-stock.sh "${args[@]}")
rc=$?
set -e
echo "runner exit status: $rc" >> "$RD/run.args"
LOGF=$LOG_DIR/$LOGN.log
cp "$LOGF" "$RD/serial.log"
python3 -I "$S/difftest/native/ut-results.py" extract "$LOGF" "$RD" > "$RD/extract.txt" 2>&1 || true
sed -n 's/^# qemu: //p' "$RD/serial.log" > "$RD/qemu.txt"
{
  echo "overlay tree sha256 $(cd "$S/qemu/overlay" && find . -type f | LC_ALL=C sort | xargs shasum -a 256 | shasum -a 256 | cut -c1-64)"
  [ -f "$S/qemu/MODEL_VERSION" ] && sed 's/^/MODEL_VERSION: /' "$S/qemu/MODEL_VERSION"
} > "$RD/model.txt"
{
  echo "# kernel problem scan of $LOGN"
  grep -anE 'BUG:|WARNING:|KASAN|UBSAN|Oops|Call trace|Kernel panic|refcount_t|list_add corruption|list_del corruption|disagrees about version|Unknown symbol' "$LOGF" || true
} > "$RD/kernel.txt"
echo "kernel problem lines: $(($(wc -l < "$RD/kernel.txt") - 1))" >> "$RD/summary.txt"
rm -rf "$WORK"
rmdir "$ROOT/a/work" 2>/dev/null || true
cat "$RD/summary.txt" >&2 2>/dev/null || true
exit "$rc"
