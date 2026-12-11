#!/bin/sh
# SPDX-License-Identifier: MIT
#
# run-vendor-driver.sh - the "vendor" variant of the P3 scenario payload
# (difftest/native/payloads/scenario/run.sh, psl.ut.variant=vendor): the bionic build of the
# difftest driver with the VENDOR literpc.so / lite_queue.so, inside the bionic root, against
# the real kernel interfaces. Installed as /payload/bionic/run-vendor-driver.sh.
#
#   run-vendor-driver.sh                 default program, see below
#   run-vendor-driver.sh PROG [ARGS...]  any program of the root (paths inside the root)
#
# Default program (BIONIC_PROG from the environment, else psl.bionic.prog=, else native):
#   native  /system/bin/driver-native-bionic (difftest/native/driver-native.c, bionic build;
#           does its own device waits, PSL_DN_* environment as for the glibc variants)
#   orig    /system/bin/copro-driver-bionic (unchanged pico-copro/difftest/driver.c, bionic
#           build); waits here for /dev/literpc_ctrl0 and /dev/lq (PSL_DN_WAIT_S, default 30 s)
#           like the scenario payload's orig variant
# with the arguments /vendor/lib64/literpc.so /vendor/lib64/lite_queue.so.
# The program runs under the path psl.bionic.exe= (inside the root), by default the path of
# its pico-copro (glibc) counterpart in the payload: /payload/bin/driver-native-dl for native,
# /payload/bin/copro-driver for orig. The vendor LiteRPC library, like pico-copro, builds client
# endpoint names from the program path, so equal paths give equal endpoint names (after the
# usual -PID-TID- normalisation) in both runs. psl.bionic.exe=/system/bin/driver-native-bionic
# keeps the real name.
# stdout = the program's stdout only (compared by P3); diagnostics, liblog messages and
# property queries on stderr. Exit status: the program's; 127 root unusable; 2 usage.
HERE=$(dirname "$0")
. "$HERE/bionic-lib.sh"

if [ $# -eq 0 ]; then
  prog=${BIONIC_PROG:-$(bionic_arg psl.bionic.prog native)}
  case "$prog" in
    native) src=/system/bin/driver-native-bionic; exe=$(bionic_arg psl.bionic.exe /payload/bin/driver-native-dl) ;;
    orig)   src=/system/bin/copro-driver-bionic; exe=$(bionic_arg psl.bionic.exe /payload/bin/copro-driver)
            if command -v psl-waitfor > /dev/null 2>&1; then
              psl-waitfor /dev/literpc_ctrl0 "${PSL_DN_WAIT_S:-30}" >&2 || true
              psl-waitfor /dev/lq "${PSL_DN_WAIT_S:-30}" >&2 || true
            fi ;;
    *) bionic_say "unknown program '$prog' (native|orig)"; exit 2 ;;
  esac
  [ -x "$BIONIC_ROOT$src" ] || { bionic_say "$src missing in $BIONIC_ROOT"; exit 127; }
  bionic_alias "$src" "$exe" || { bionic_say "cannot create $exe"; exit 127; }
  bionic_say "program $prog: $src as $exe"
  set -- "$exe" /vendor/lib64/literpc.so /vendor/lib64/lite_queue.so
fi
exec sh "$HERE/run-in-root.sh" "$@"
