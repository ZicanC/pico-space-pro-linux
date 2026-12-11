#!/bin/sh
# SPDX-License-Identifier: MIT
#
# run-in-root.sh - run one program of the bionic root against the real /dev, /sys and debugfs.
# Installed as /payload/bionic/run-in-root.sh (userspace/bionic/build-root.sh).
#
#   run-in-root.sh PROG [ARGS...]        PROG and ARGS are paths inside the root
#
# Sets up the mounts and psl-logd (bionic-lib.sh), runs PROG with chroot, undoes the mounts and
# then reports the liblog messages ("bionic: logcat: ...") and the property queries
# ("bionic: prop: ...") on stderr. stdout carries only PROG's stdout.
# Exit status: PROG's; 127 if the root cannot be set up; 2 usage.
. "$(dirname "$0")/bionic-lib.sh"

[ $# -ge 1 ] || { echo "usage: run-in-root.sh PROG [ARGS...]" >&2; exit 2; }
if ! bionic_setup; then
  bionic_teardown
  exit 127
fi
bionic_say "run: $* (root $BIONIC_ROOT, props=$BIONIC_PROPS, logd=$BIONIC_LOGD)"
bionic_run "$@"
rc=$?
bionic_teardown
bionic_report
bionic_say "exit status $rc"
exit "$rc"
