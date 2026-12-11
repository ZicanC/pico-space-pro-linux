#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
#
# B8 load check of the sensor modules (SENSOR=1 run-b.sh / run-c.sh sensor-load): the modules
# are loaded and bound, the four device nodes exist from probe on, and open() either works
# (device model with the sensor service) or fails cleanly (model without it: the name service
# answers "unknown", docs/b8-sensor-spec.md R5 / 3.1) without leaving a client endpoint or a
# kernel problem behind. Prints a UT SENSORLOAD section and a verdict line.
. /payload/common.sh
ut_env sensor-load
ut_wait_devices
NODES="copro_sensor copro_ctrl copro_tracker copro_als"
fail=0
epts() { ls /sys/class/literpc 2>/dev/null | grep -c '^literpc[0-9]'; }
{
  echo "# modules"
  for m in psl_literpc psl_litequeue psl_copro_sensor psl_copro_als; do
    if [ -d "/sys/module/$m" ]; then echo "module $m loaded"; else echo "module $m MISSING"; fail=1; fi
  done
  echo "# platform devices: device driver"
  for d in psl_copro_sensor psl_copro_als; do
    drv=none
    [ -e "/sys/bus/platform/devices/$d/driver" ] && drv=$(basename "$(readlink "/sys/bus/platform/devices/$d/driver")")
    echo "$d driver=$drv"
    [ "$drv" = "$d" ] || fail=1
  done
  echo "# device nodes (misc class, /dev)"
  for n in $NODES; do
    psl-waitfor "/dev/$n" 5 > /dev/null 2>&1 || true
    s=no; [ -e "/sys/class/misc/$n/dev" ] && s=$(cat "/sys/class/misc/$n/dev" | cut -d: -f1)
    t=no; [ -c "/dev/$n" ] && t=chardev
    echo "$n sysfs_major=$s dev=$t"
    [ "$s" = 10 ] && [ "$t" = chardev ] || fail=1
  done
  echo "# open + close of every node: result, LiteRPC endpoint devices before / after"
  for n in $NODES; do
    b=$(epts)
    if msg=$( (: < "/dev/$n") 2>&1 ); then r="ok"; else r="failed: ${msg##*: }"; fi
    echo "open /dev/$n -> $r (endpoints $b -> $(epts))"
    [ "$b" = "$(epts)" ] || fail=1
  done
  echo "# second round (the first must not have left a session behind)"
  for n in $NODES; do
    if msg=$( (: < "/dev/$n") 2>&1 ); then r="ok"; else r="failed: ${msg##*: }"; fi
    echo "open /dev/$n -> $r"
  done
  echo "# read is not supported"
  for n in copro_sensor; do
    if msg=$( (dd if="/dev/$n" bs=16 count=1 > /dev/null) 2>&1 ); then echo "read /dev/$n -> ok"; else echo "read /dev/$n -> ${msg##*: }"; fi
  done
  echo "# kernel messages of the sensor modules"
  dmesg | grep -E 'psl_copro_(sensor|als)' | sed 's/^\[[ 0-9.]*\] //'
  echo "# kernel problems"
  p=$(dmesg | grep -cE 'BUG:|WARNING:|Oops|Call trace|KASAN|UBSAN|lockdep|refcount_t')
  echo "problem lines: $p"
  [ "$p" = 0 ] || fail=1
  echo "fail=$fail"
} > "$UT_TMP/sensorload.txt" 2>&1
ut_section SENSORLOAD "$UT_TMP/sensorload.txt"
if [ "$fail" = 0 ]; then echo "sensor-load: PASS"; else echo "sensor-load: FAIL"; fi
[ "$fail" = 0 ]
