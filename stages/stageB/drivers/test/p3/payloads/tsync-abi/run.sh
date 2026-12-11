#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
#
# B8 run name "tsync-abi": userspace/tsync-tests/tsync-abi, phase "common" (the part that is
# identical on the stock time_sync module and on psl_time_sync), in a fresh boot. Composed over
# the base payload out/userspace/payload/b8 (+ bin/tsync-abi). The Vivian side is the device
# model's time-sync peer, armed by a model scenario file ("tsync on", "tsync arm T0 PERIOD
# COUNT" and one "tsync set mcu-off" before every pulse; scripts/b8-run.sh writes it and passes
# the same schedule here).
#
# Kernel command line:
#   psl.ut.tsync=ARG[,ARG..]   tsync-abi arguments (required: --t0,MS,--period,MS,--cnt-period,NS,
#                              --vclock,peer ...); psl.ut.wait=S (device wait), psl.ut.timeout=S
# Sections: UT ENV, UT TSYNC-ENV, UT TSYNC-TAP (stdout + stderr of tsync-abi: compared byte for
# byte between the configurations), UT TSYNC-RC.
. /payload/common.sh

ARGS=$(ut_arg psl.ut.tsync "" | tr ',' ' ')
TMO=$(ut_arg psl.ut.timeout 600)
ut_env "tsync-abi args=$ARGS"
ut_wait_devices
psl-waitfor /dev/copro_ts "$UT_WAIT" || true
{
  echo "# sensor / time-sync modules"
  ls /sys/module | grep -E 'sensor|_als|copro_common|time_sync|tsync' | sort
  echo "# device nodes"
  ls /dev | grep -E '^copro_' | sort
  echo "# counter"
  dmesg | grep -E 'arch_timer: .*running at' | sed 's/^.*arch_timer: //'
  echo "uptime_at_start=$(cut -d' ' -f1 /proc/uptime)"
} > "$UT_TMP/tsync-env.txt" 2>&1
echo "tsync-abi: running: tsync-abi --phase common $ARGS"
# shellcheck disable=SC2086
timeout "$TMO" /payload/bin/tsync-abi --phase common $ARGS > "$UT_TMP/tsync.tap" 2>&1
rc=$?
echo "rc=$rc" > "$UT_TMP/rc.txt"
echo "tsync-abi: exit status $rc ($(grep -c '^ok ' "$UT_TMP/tsync.tap") ok, $(grep -c '^not ok ' "$UT_TMP/tsync.tap") not ok, $(grep -c '^Bail out' "$UT_TMP/tsync.tap") bail out)"
echo "uptime_at_end=$(cut -d' ' -f1 /proc/uptime)" >> "$UT_TMP/tsync-env.txt"
ut_section TSYNC-ENV "$UT_TMP/tsync-env.txt"
ut_section TSYNC-TAP "$UT_TMP/tsync.tap"
ut_section TSYNC-RC "$UT_TMP/rc.txt"
exit "$rc"
