#!/bin/sh
# SPDX-License-Identifier: MIT
#
# payload-run.sh - /payload/run.sh of the bionic test payload (out/bionic/payload, made by
# userspace/bionic/build-root.sh; the root itself is /payload/bionic).
#
# Runs the tests named by psl.bionic.tests (comma separated, default smoke,native) one after
# the other, each in a fresh chroot setup (run-in-root.sh / run-vendor-driver.sh):
#   smoke   /system/bin/bionic-smoke: linker64 + bionic libc start, dlopen of the vendor
#           literpc.so / lite_queue.so, the 12 API symbols, literpc_connect_server and lq_open
#           (must fail gracefully without LiteRPC / LiteQueue service); waits first up to
#           psl.bionic.wait s for /dev/literpc_ctrl0 and /dev/lq
#   native  run-vendor-driver.sh: driver-native (bionic) + vendor libraries (the P3 scenario)
#   orig    run-vendor-driver.sh with BIONIC_PROG=orig: the unchanged driver.c (bionic)
# Kernel command line: psl.bionic.tests=, psl.bionic.wait=S (device waits, also PSL_DN_WAIT_S;
# default 30), psl.bionic.timeout=S (per test, default 600), plus the psl.bionic.* options of
# bionic-lib.sh / run-vendor-driver.sh.
# Output sections (console loglevel lowered while printing):
#   -----BEGIN PSL BIONIC <NAME>-----  ...  -----END PSL BIONIC <NAME>-----
#   ENV, then per test <TEST>-STDOUT, <TEST>-STDERR, <TEST>-RC;
#   each followed by "bionic: sha256 <NAME> <sha256> <bytes>".
# Exit status: 0 = smoke (if run) loaded and resolved everything and no test hit a timeout,
# a dlopen/symbol error (3) or an unusable root (127); else the first such status.
. /payload/bionic/bionic-lib.sh

TESTS=$(bionic_arg psl.bionic.tests smoke,native)
WAIT=$(bionic_arg psl.bionic.wait 30)
TMO=$(bionic_arg psl.bionic.timeout 600)
export PSL_DN_WAIT_S=$WAIT
T=$BIONIC_TMP/payload
mkdir -p "$T"

section() {   # NAME FILE
  _pk=$(cut -f1 /proc/sys/kernel/printk 2>/dev/null)
  echo 1 > /proc/sys/kernel/printk 2>/dev/null
  echo "-----BEGIN PSL BIONIC $1-----"
  if [ -f "$2" ]; then
    cat "$2"
    [ -n "$(tail -c 1 "$2")" ] && echo
  fi
  echo "-----END PSL BIONIC $1-----"
  if [ -f "$2" ]; then
    echo "bionic: sha256 $1 $(sha256sum "$2" | cut -d' ' -f1) $(wc -c < "$2")"
  else
    echo "bionic: sha256 $1 missing 0"
  fi
  [ -n "$_pk" ] && echo "$_pk" > /proc/sys/kernel/printk 2>/dev/null
}

stack() {
  if [ -d /sys/module/psl_literpc ] || [ -d /sys/module/psl_litequeue ] || [ -d /sys/module/psl_vivian_pci ]; then
    echo psl
  elif [ -d /sys/module/copro_literpc ] || [ -d /sys/module/copro_litequeue ] || [ -d /sys/module/copro_pcie ]; then
    echo stock
  else
    echo none
  fi
}

{
  echo "kernel=$(uname -r)"
  echo "stack=$(stack)"
  echo "cmdline_bionic=$(tr ' ' '\n' < /proc/cmdline | grep '^psl\.bionic\.' | tr '\n' ' ')"
  echo "tests=$TESTS wait=$WAIT timeout=$TMO props=$BIONIC_PROPS logd=$BIONIC_LOGD"
  echo "randomize_va_space=$(cat /proc/sys/kernel/randomize_va_space 2>/dev/null)"
  echo "root_kib=$(du -sk "$BIONIC_ROOT" | cut -f1) files=$(find "$BIONIC_ROOT" -type f | wc -l)"
  [ -f "$BIONIC_ROOT/MANIFEST.txt" ] && echo "manifest_sha256=$(sha256sum "$BIONIC_ROOT/MANIFEST.txt" | cut -c1-16)"
  echo "devnodes=$(ls /dev | grep -E '^(literpc|lq$)' | tr '\n' ' ')"
} > "$T/env.txt" 2>&1
section ENV "$T/env.txt"

prc=0
note_rc() {   # RC: first "hard" failure becomes the payload status
  case "$1" in
    3|124|125|126|127|137|143) [ "$prc" = 0 ] && prc=$1 ;;
  esac
}

for t in $(echo "$TESTS" | tr ',' ' '); do
  U=$(echo "$t" | tr 'a-z' 'A-Z')
  case "$t" in
    smoke)
      psl-waitfor /dev/literpc_ctrl0 "$WAIT" || true
      psl-waitfor /dev/lq "$WAIT" || true
      set -- sh /payload/bionic/run-in-root.sh /system/bin/bionic-smoke ;;
    native) set -- env BIONIC_PROG=native sh /payload/bionic/run-vendor-driver.sh ;;
    orig)   set -- env BIONIC_PROG=orig sh /payload/bionic/run-vendor-driver.sh ;;
    *) echo "bionic payload: unknown test '$t'"; continue ;;
  esac
  echo "bionic payload: test $t: $*"
  timeout "$TMO" "$@" > "$T/$t.out" 2> "$T/$t.err" < /dev/null
  rc=$?
  echo "rc=$rc" > "$T/$t.rc"
  echo "bionic payload: test $t exit status $rc"
  section "$U-STDOUT" "$T/$t.out"
  section "$U-STDERR" "$T/$t.err"
  section "$U-RC" "$T/$t.rc"
  [ "$t" = smoke ] && [ "$rc" != 0 ] && [ "$prc" = 0 ] && prc=$rc
  note_rc "$rc"
done
exit "$prc"
