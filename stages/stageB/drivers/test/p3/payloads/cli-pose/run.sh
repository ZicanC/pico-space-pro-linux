#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
#
# P3 (b) extra: copro-cli pose WITH start (pc_tracking_open + createDataChannel + START, then
# SlamDataQueue reads from the COPRO queue mapping), vivian-ep pose-producer=on. Pose values
# depend on guest timing: structural check only (3 pose lines, conf=3 st=1).
. /payload/common.sh
ut_env cli-pose
ut_wait_devices
{
  echo "\$ copro-cli pose 3"
  timeout 60 /payload/bin/copro-cli pose 3 2>&1
  echo "rc=$?"
  echo "\$ copro-cli lq-info SlamDataQueue"
  timeout 30 /payload/bin/copro-cli lq-info SlamDataQueue 2>&1
  echo "rc=$?"
} > "$UT_TMP/cli.txt"
ut_section CLI "$UT_TMP/cli.txt"
n=$(grep -c '^ts=.* conf=3 st=1 ' "$UT_TMP/cli.txt")
echo "cli-pose: $n pose line(s) with conf=3 st=1"
[ "$n" -ge 3 ]
