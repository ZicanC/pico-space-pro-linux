#!/bin/sh
# SPDX-License-Identifier: MIT
#
# P3 reference payload (v) "cli-ref" (owner ref-a; installed as /payload/run.sh by
# qemu/test/p3/build-p3-payload.sh next to the userspace cli payload's common.sh and
# copro-cli): the copro-cli commands of the P3 task, in this order, in a fresh boot:
#   domains, lookup brpc_tracking_svr, lq-info SlamDataQueue, pose 50, lq-info SlamDataQueue
# then the transcript cut marker 'echo __END__' through sim_ctl (device-spec 14.3 N17).
# The pose producer must be enabled on the device (--device-props pose-producer=on): this is
# the only reference run with it on.
# Sections: UT ENV, UT CLI.
. /payload/common.sh

CT=$(ut_arg psl.ut.cli_timeout 60)
ut_env cli-ref
ut_wait_devices
run() {
  echo "\$ copro-cli $*"
  timeout "$CT" /payload/bin/copro-cli "$@" 2>&1
  echo "rc=$?"
}
{
  run domains
  run lookup brpc_tracking_svr
  run lq-info SlamDataQueue
  run pose 50
  run lq-info SlamDataQueue
  echo "\$ p3-simctl 'echo __END__'"
  timeout "$CT" /payload/bin/p3-simctl "echo __END__" 2>&1
  echo "rc=$?"
} > "$UT_TMP/cli.txt"
ut_section CLI "$UT_TMP/cli.txt"
exit 0
