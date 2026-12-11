#!/bin/sh
# SPDX-License-Identifier: MIT
#
# P3 payload "abi-common" (owner p3-ab; installed as /payload/run.sh by
# qemu/test/p3/build-abi-common.sh next to the frozen abi payload's common.sh and abi-tests,
# plus bin/p3-simctl from cli-ref). Same payload, same command line on every configuration:
#   1. abi-tests --wait S --no-traps [psl.ut.abi extras]: the case set common to the stock and
#      the clean-room stacks (the panic traps lr15/lq20 are off on every stack; on the stock
#      stack they would SKIP anyway, docs/p0-feasibility.md section 8);
#   2. the transcript cut marker 'echo __END__' through sim_ctl (device-spec 14.3 N17), so that
#      the poweroff teardown (stock copro_pci .shutdown) lies outside the compared window as in
#      every other P3 run name (driver-plan 8 item 3: shutdown traffic after the N17 cut is an
#      allowed difference). The plain 'abi' payload sends no marker.
# Sections: UT ENV, UT ABI-TAP, UT ABI-STDERR, UT ABI-RC, UT ABI-END.
. /payload/common.sh

EXTRA=$(ut_arg psl.ut.abi "" | tr ',' ' ')
ut_env "abi-common args=$EXTRA"
echo "abi: running: abi-tests --wait $UT_WAIT --no-traps $EXTRA"
# shellcheck disable=SC2086
timeout "$UT_TIMEOUT" /payload/bin/abi-tests --wait "$UT_WAIT" --no-traps $EXTRA > "$UT_TMP/abi.tap" 2> "$UT_TMP/abi.err"
rc=$?
echo "rc=$rc" > "$UT_TMP/rc.txt"
{
  echo "\$ p3-simctl 'echo __END__'"
  timeout 60 /payload/bin/p3-simctl "echo __END__" 2>&1
  echo "rc=$?"
} > "$UT_TMP/end.txt"
echo "abi: exit status $rc ($(grep -c '^ok ' "$UT_TMP/abi.tap") ok, $(grep -c '^not ok ' "$UT_TMP/abi.tap") not ok, $(grep -c '# SKIP' "$UT_TMP/abi.tap") skip)"
ut_section ABI-TAP "$UT_TMP/abi.tap"
ut_section ABI-STDERR "$UT_TMP/abi.err"
ut_section ABI-RC "$UT_TMP/rc.txt"
ut_section ABI-END "$UT_TMP/end.txt"
exit "$rc"
