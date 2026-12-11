#!/bin/sh
# SPDX-License-Identifier: MIT
#
# scenario payload: one run of the difftest scenario (driver-native, docs/p0-feasibility.md
# section 8) in a fresh boot, optionally under the strace recorder (section 8 (e)).
#
# Kernel command line:
#   psl.ut.variant=static|dl|orig|vendor  (default static)
#       static  /payload/bin/driver-native-static (pico-copro linked in)
#       dl      /payload/bin/driver-native-dl + /payload/lib/libpicocopro.so (dlopen)
#       orig    /payload/bin/copro-driver = unchanged pico-copro/difftest/driver.c + dlopen
#               (copro-sim "state" commands, no waits: informational only)
#       vendor  /payload/bionic/run-vendor-driver.sh (provided by the bionic agent: bionic
#               driver-native + vendor literpc.so / lite_queue.so; arguments = the program)
#   psl.ut.strace=1|0   (default 1) record syscalls with strace -f -X raw -xx
#   psl.ut.suspend=skip|hook (default skip) step 15 suspend sub-step (PSL_DN_SUSPEND)
#   psl.ut.wait=S, psl.ut.timeout=S (common.sh)
# Sections: UT ENV, UT DRIVER-STDOUT, UT DRIVER-STDERR, UT DRIVER-RC, UT STRACE-RAW (strace=1),
#           UT DIFF-VS-COPRO-SIM (diff -u against the earlier copro-sim vendor.out).
. /payload/common.sh

VARIANT=$(ut_arg psl.ut.variant static)
STRACE=$(ut_arg psl.ut.strace 1)
export PSL_DN_WAIT_S=$UT_WAIT
export PSL_DN_SUSPEND=$(ut_arg psl.ut.suspend skip)
LOADER=/payload/lib/ld-linux-aarch64.so.1
LIB=/payload/lib/libpicocopro.so
ut_env "scenario variant=$VARIANT strace=$STRACE"

envset=""
case "$VARIANT" in
  static) set -- /payload/bin/driver-native-static ;;
  dl)     set -- /payload/bin/driver-native-dl "$LIB" "$LIB"; envset=LD_LIBRARY_PATH=/payload/lib ;;
  orig)   # driver.c does not wait for the devices itself
          psl-waitfor /dev/literpc_ctrl0 "$UT_WAIT" || true
          psl-waitfor /dev/lq "$UT_WAIT" || true
          set -- /payload/bin/copro-driver "$LIB" "$LIB"; envset=LD_LIBRARY_PATH=/payload/lib ;;
  vendor) if [ ! -x /payload/bionic/run-vendor-driver.sh ]; then
            echo "scenario: variant vendor needs /payload/bionic/run-vendor-driver.sh (bionic agent)" > "$UT_TMP/driver.err"
            echo "rc=127" > "$UT_TMP/rc.txt"
            ut_section DRIVER-STDERR "$UT_TMP/driver.err"; ut_section DRIVER-RC "$UT_TMP/rc.txt"
            exit 127
          fi
          set -- /payload/bionic/run-vendor-driver.sh ;;
  *) echo "scenario: unknown psl.ut.variant=$VARIANT" >&2; exit 2 ;;
esac

# strace (dynamic glibc) runs through the loader so that LD_LIBRARY_PATH never reaches a
# bionic tracee; the glibc dl variants get it through strace -E.
if [ "$STRACE" = 1 ]; then
  sargs="-f -q -X raw -s 1100 -xx -o $UT_TMP/strace.raw -e trace=openat,ioctl,mmap,munmap,read,write,close,getdents64,ppoll"
  [ -n "$envset" ] && sargs="$sargs -E $envset"
  # shellcheck disable=SC2086
  set -- "$LOADER" --library-path /payload/lib /payload/bin/strace $sargs -- "$@"
elif [ -n "$envset" ]; then
  set -- env "$envset" "$@"
fi
echo "scenario: running: $*"
timeout "$UT_TIMEOUT" "$@" > "$UT_TMP/driver.out" 2> "$UT_TMP/driver.err"
rc=$?
echo "rc=$rc" > "$UT_TMP/rc.txt"
echo "scenario: exit status $rc"

ut_section DRIVER-STDOUT "$UT_TMP/driver.out"
ut_section DRIVER-STDERR "$UT_TMP/driver.err"
ut_section DRIVER-RC "$UT_TMP/rc.txt"
[ "$STRACE" = 1 ] && ut_section STRACE-RAW "$UT_TMP/strace.raw"
if [ -f /payload/ref/vendor.out ]; then
  diff -u /payload/ref/vendor.out "$UT_TMP/driver.out" > "$UT_TMP/diff.txt" 2>&1
  echo "diff exit status $?" >> "$UT_TMP/diff.txt"
  ut_section DIFF-VS-COPRO-SIM "$UT_TMP/diff.txt"
fi
exit "$rc"
