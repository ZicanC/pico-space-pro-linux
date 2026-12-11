#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
#
# B8 run name "cli-imu": the patched copro-cli sensor commands (imu / sensor) against the sensor
# path, device model in step mode. Composed over the base payload out/userspace/payload/b8.
# Every command is a new session (sample numbers restart at 0), so with the synthetic events of
# docs/b8-sensor-spec.md 4.3 the CLI section is byte-identical between the configurations:
#   1. imu 20 1000                         acc + gyro, decoded, arrival order
#   2. imu 8 1000 --raw                    the same events as hex
#   3. imu 5 --group --norm --types 1,2,3  grouped by type, timestamps relative
#   4. sensor --dev ctrl / tracker, type 10 on copro_sensor   packed raw IMU layouts
#   5. sensor --types 11,12 --q ...        ALS / flicker raw with parameter words
#   6. sensor --dev als --types 13,14      4992-byte elements (only when /dev/copro_als exists)
# For each command: copro-cli configures the sensors and creates a ready file, then this script
# has the model produce the events (sensor-abi --simctl 'sensor-emit ...'), copro-cli prints them.
# Sections: UT ENV, UT CLI, UT CLI-STDERR. Last line "cli-imu: N event line(s), M command(s) failed".
. /payload/common.sh
CLI=/payload/bin/copro-cli-b8
SA=/payload/bin/sensor-abi
CT=$(ut_arg psl.ut.cli_timeout 120)
READY=$UT_TMP/ready
NBAD=0

ut_env cli-imu
ut_wait_devices
psl-waitfor /dev/copro_sensor "$UT_WAIT" || true
# Settle (psl.ut.settle_ms, default 1000): the first "domain online" event of the boot can be only
# a few ms old here. The stock copro_sensor reacts to it 100 ms later, and if a client has
# configured a sensor by then it sets up a second session without closing the first (README
# section 11, finding F-1). The comparison is about the steady state, so wait that window out;
# psl.ut.settle_ms=0 reproduces the race.
usleep "$(($(ut_arg psl.ut.settle_ms 1000) * 1000))"

# step '<emit types>' <rounds> <copro-cli arguments...>
step() {
  types=$1; rounds=$2; shift 2
  echo "\$ copro-cli $*"
  rm -f "$READY"
  # copro-cli's output goes to a file and is printed after the simctl line: both would
  # otherwise write to the section concurrently and their order would depend on timing
  timeout "$CT" "$CLI" "$@" --ready "$READY" --timeout-ms 30000 > "$UT_TMP/step.out" 2>> "$UT_TMP/cli.err" &
  pid=$!
  w=0
  while [ ! -e "$READY" ] && [ "$w" -lt 600 ] && kill -0 "$pid" 2> /dev/null; do usleep 100000; w=$((w + 1)); done
  if [ -e "$READY" ]; then
    echo "\$ simctl sensor-emit $types $rounds -> $("$SA" --simctl "sensor-emit $types $rounds" 2>> "$UT_TMP/cli.err")"
  else
    echo "(copro-cli did not get ready)"
  fi
  wait "$pid"
  rc=$?
  cat "$UT_TMP/step.out"
  echo "rc=$rc"
  [ "$rc" = 0 ] || NBAD=$((NBAD + 1))
}

: > "$UT_TMP/cli.err"
{
  step 1,2 10 imu 20 1000
  step 1,2 4 imu 8 1000 --raw
  step 1,2,3 5 imu 5 --group --norm --types 1,2,3
  step 6 6 sensor 6 --dev ctrl --types 6
  step 7 4 sensor 4 --dev tracker --types 7
  step 10 4 sensor 4 500 --types 10
  step 11,12 2 sensor 4 270 --types 11,12 --q 0,0x70200,35970,0x1f40200
  if [ -e /dev/copro_als ]; then
    step 13,14 2 sensor 4 10 --dev als --types 13,14 --q 0,0x70200,35970,0x1f40200
  else
    echo "(no /dev/copro_als: step 6 not run)"
  fi
  echo "failed=$NBAD"
} > "$UT_TMP/cli.txt"
ut_section CLI "$UT_TMP/cli.txt"
ut_section CLI-STDERR "$UT_TMP/cli.err"
NBAD=$(sed -n 's/^failed=//p' "$UT_TMP/cli.txt")
echo "cli-imu: $(grep -c '^type=' "$UT_TMP/cli.txt") event line(s), $NBAD command(s) failed"
[ "$NBAD" = 0 ]
