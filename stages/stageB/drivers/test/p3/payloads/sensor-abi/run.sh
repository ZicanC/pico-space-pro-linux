#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
#
# B8 run name "sensor-abi": userspace/sensor-tests/sensor-abi (TAP) in a fresh boot. Base payload
# out/userspace/payload/b8 (bin/sensor-abi, bin/copro-cli-b8 = the fully patched copro-cli).
# Needs the sensor drivers (/dev/copro_sensor, copro_ctrl, copro_tracker, copro_als) and the
# device model's sensor service in step mode with its hooks (docs/b8-sensor-spec.md 4.1).
#
# Kernel command line:
#   psl.ut.sensor=ARG[,ARG..]  extra sensor-abi arguments, comma-separated, e.g.
#                              psl.ut.sensor=--only,s02,s03  or  psl.ut.sensor=--traps (clean-room
#                              stack only)  or  psl.ut.sensor=--strict-errno
#   psl.ut.wait=S (device wait, default 30), psl.ut.timeout=S (default 1800 here)
# Sections: UT ENV, UT SENSOR-ENV, UT SENSOR-TAP (stdout: compared byte for byte between the
# configurations), UT SENSOR-STDERR (timings, incidental errno notes: not compared), UT SENSOR-RC.
. /payload/common.sh

EXTRA=$(ut_arg psl.ut.sensor "" | tr ',' ' ')
TMO=$(ut_arg psl.ut.timeout 1800)
ut_env "sensor-abi args=$EXTRA"
ut_wait_devices
psl-waitfor /dev/copro_sensor "$UT_WAIT" || true
# Settle (psl.ut.settle_ms, default 1000): the first "domain online" event of the boot can be only
# a few ms old here. The stock copro_sensor reacts to it 100 ms later, and if a client has
# configured a sensor by then it sets up a second session without closing the first (README
# section 11, finding F-1). The comparison is about the steady state, so wait that window out;
# psl.ut.settle_ms=0 reproduces the race.
usleep "$(($(ut_arg psl.ut.settle_ms 1000) * 1000))"
{
  echo "# sensor / time-sync modules"
  ls /sys/module | grep -E 'sensor|_als|copro_common|time_sync|tsync' | sort
  echo "# device nodes"
  ls /dev | grep -E '^copro_' | sort
} > "$UT_TMP/sensor-env.txt" 2>&1
echo "sensor-abi: running: sensor-abi --wait $UT_WAIT $EXTRA"
# shellcheck disable=SC2086
timeout "$TMO" /payload/bin/sensor-abi --wait "$UT_WAIT" $EXTRA > "$UT_TMP/sensor.tap" 2> "$UT_TMP/sensor.err"
rc=$?
echo "rc=$rc" > "$UT_TMP/rc.txt"
echo "sensor-abi: exit status $rc ($(grep -c '^ok ' "$UT_TMP/sensor.tap") ok, $(grep -c '^not ok ' "$UT_TMP/sensor.tap") not ok, $(grep -c '# SKIP' "$UT_TMP/sensor.tap") skip)"
ut_section SENSOR-ENV "$UT_TMP/sensor-env.txt"
ut_section SENSOR-TAP "$UT_TMP/sensor.tap"
ut_section SENSOR-STDERR "$UT_TMP/sensor.err"
ut_section SENSOR-RC "$UT_TMP/rc.txt"
exit "$rc"
