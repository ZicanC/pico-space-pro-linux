#!/bin/sh
# SPDX-License-Identifier: MIT
#
# abi payload: kernel ABI conformance tests (userspace/abi-tests, TAP) in a fresh boot.
#
# Kernel command line:
#   psl.ut.abi=ARG[,ARG..]  extra abi-tests arguments, comma-separated, e.g.
#                           psl.ut.abi=--disruptive  or  psl.ut.abi=--only,lq
#   psl.ut.wait=S (device wait, default 30), psl.ut.timeout=S (default 600)
# Sections: UT ENV, UT ABI-TAP (stdout of abi-tests), UT ABI-STDERR, UT ABI-RC.
. /payload/common.sh

EXTRA=$(ut_arg psl.ut.abi "" | tr ',' ' ')
ut_env "abi args=$EXTRA"
echo "abi: running: abi-tests --wait $UT_WAIT $EXTRA"
# shellcheck disable=SC2086
timeout "$UT_TIMEOUT" /payload/bin/abi-tests --wait "$UT_WAIT" $EXTRA > "$UT_TMP/abi.tap" 2> "$UT_TMP/abi.err"
rc=$?
echo "rc=$rc" > "$UT_TMP/rc.txt"
echo "abi: exit status $rc ($(grep -c '^ok ' "$UT_TMP/abi.tap") ok, $(grep -c '^not ok ' "$UT_TMP/abi.tap") not ok, $(grep -c '# SKIP' "$UT_TMP/abi.tap") skip)"
ut_section ABI-TAP "$UT_TMP/abi.tap"
ut_section ABI-STDERR "$UT_TMP/abi.err"
ut_section ABI-RC "$UT_TMP/rc.txt"
exit "$rc"
