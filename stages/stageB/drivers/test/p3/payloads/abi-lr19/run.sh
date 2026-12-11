#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
#
# P3 (b) extra: abi-tests lr19 (LiteRPC address pool exhaustion, 1024 endpoints) alone, with
# the RLIMIT_NOFILE soft limit raised (ulimit -n 4096) and a 1800 s case timeout (x3 for this
# exhaustive case), so that it also completes on the debug kernel; then a kmemleak scan and
# the DMA-API error count after the 1024 endpoint devices were created and destroyed.
. /payload/common.sh
KML=/sys/kernel/debug/kmemleak
ut_env abi-lr19
[ -e "$KML" ] && echo clear > "$KML"
( ulimit -n 4096; timeout 7200 /payload/bin/abi-tests --wait "$UT_WAIT" --exhaustive --timeout 1800 --only lr19 ) > "$UT_TMP/abi.tap" 2> "$UT_TMP/abi.err"
rc=$?
echo "rc=$rc" > "$UT_TMP/rc.txt"
{
  if [ -e "$KML" ]; then
    echo scan > "$KML"; sleep 6; echo scan > "$KML"
    echo "kmemleak unreferenced objects: $(grep -c 'unreferenced object' "$KML")"
    head -n 80 "$KML"
  fi
  [ -e /sys/kernel/debug/dma-api/error_count ] && echo "dma-api error_count: $(cat /sys/kernel/debug/dma-api/error_count)"
  [ -e /proc/lockdep_stats ] && grep debug_locks /proc/lockdep_stats
} > "$UT_TMP/debug.txt" 2>&1
ut_section ABI-TAP "$UT_TMP/abi.tap"
ut_section ABI-STDERR "$UT_TMP/abi.err"
ut_section ABI-RC "$UT_TMP/rc.txt"
ut_section DEBUG-REPORTS "$UT_TMP/debug.txt"
exit "$rc"
