#!/bin/sh
# SPDX-License-Identifier: MIT
#
# cli payload: pico-copro host tests (static test_host) and copro-cli commands against the
# real drivers + device model, in a fresh boot.
#
# Kernel command line: psl.ut.wait=S (wait for /dev/literpc_ctrl0 and /dev/lq, default 30),
#   psl.ut.cli_timeout=S (per command, default 30), psl.ut.pose=1 (also "copro-cli pose 3
#   --no-start": needs the model's pose producer, device-spec 13.5).
# Sections: UT ENV, UT TEST-HOST, UT CLI (each command: "$ cmd", output, "rc=N").
. /payload/common.sh

CT=$(ut_arg psl.ut.cli_timeout 30)
ut_env cli

# 1. device-independent unit tests of pico-copro (must pass everywhere)
( cd "$UT_TMP" && timeout "$CT" /payload/bin/test_host ) > "$UT_TMP/test_host.txt" 2>&1
echo "rc=$?" >> "$UT_TMP/test_host.txt"
ut_section TEST-HOST "$UT_TMP/test_host.txt"

# 2. copro-cli (does not wait for devices itself; pico-copro caches a failed /dev/lq open)
ut_wait_devices
run() {
  echo "\$ copro-cli $*"
  timeout "$CT" /payload/bin/copro-cli "$@" 2>&1
  echo "rc=$?"
}
{
  run domains
  run lookup brpc_tracking_svr
  run lookup sim_ctl_svr
  run lookup missing_svr
  run lq-info TestQueue
  run lq-info NoSuchQueue
  run track-cmd 0x0a 3 0
  run track-cmd 0x0b 0 0
  [ "$(ut_arg psl.ut.pose 0)" = 1 ] && run pose 3 --no-start
} > "$UT_TMP/cli.txt"
ut_section CLI "$UT_TMP/cli.txt"
exit 0
