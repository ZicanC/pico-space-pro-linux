# shellcheck shell=sh
# SPDX-License-Identifier: MIT
#
# bionic-lib.sh - run programs of the bionic root in the stage B test initramfs (busybox sh).
# Installed as /payload/bionic/bionic-lib.sh by userspace/bionic/build-root.sh; sourced by
# run-in-root.sh, run-vendor-driver.sh and the bionic payload run.sh.
#
# The root (default /payload/bionic, BIONIC_ROOT overrides) holds the stock linker64, the
# bionic libraries, the vendor literpc.so / lite_queue.so and their dependencies, the bionic
# test programs and /linkerconfig/ld.config.txt (see userspace/bionic/README.md). Programs run
# with chroot into it; the real kernel interfaces are made visible inside:
#   ROOT/proc  new procfs        ROOT/sys  rbind of /sys (with debugfs at /sys/kernel/debug)
#   ROOT/dev   rbind of /dev     (the resident "mdev -d" of /init keeps creating nodes there)
#   ROOT/tmp   tmpfs
#
# Kernel command line options (all optional):
#   psl.bionic.props=log|off|FILE  __system_property_get of the vendor libraries:
#                                  log (default): LD_PRELOAD libpslprops.so, every value empty
#                                  (same as bionic without a property area), each call logged;
#                                  FILE (path inside the root, e.g. /psl/props.txt): values from
#                                  its "name=value" lines, logged; off: no preload (bionic's own
#                                  function, which finds no property area in the guest)
#   psl.bionic.logd=1|0            psl-logd on /dev/socket/logdw collects liblog messages
#                                  (default 1)
# Diagnostics go to stderr with the prefix "bionic: "; nothing here writes to stdout.

BIONIC_ROOT=${BIONIC_ROOT:-/payload/bionic}
BIONIC_TMP=${BIONIC_TMP:-/tmp/bionic}
BIONIC_SOCK=/dev/socket/logdw
BIONIC_MOUNTED=""
BIONIC_LOGD_PID=""

bionic_say() { echo "bionic: $*" >&2; }

# bionic_arg KEY DEFAULT: value of the last KEY=VALUE on the kernel command line
bionic_arg() {
  _v=$2
  for _a in $(cat /proc/cmdline 2>/dev/null); do
    case "$_a" in "$1"=*) _v=${_a#*=} ;; esac
  done
  echo "$_v"
}

# the environment variables of the same name override the kernel command line
BIONIC_PROPS=${BIONIC_PROPS:-$(bionic_arg psl.bionic.props log)}
BIONIC_LOGD=${BIONIC_LOGD:-$(bionic_arg psl.bionic.logd 1)}

# _bionic_is_mnt PATH: something is mounted on PATH (busybox has no mountpoint applet here)
_bionic_is_mnt() { grep -q " $1 " /proc/mounts 2>/dev/null; }

# _bionic_mount DIR MOUNT-ARGS...: mount on ROOT/DIR unless something is mounted there already
_bionic_mount() {
  _t=$BIONIC_ROOT$1
  shift
  mkdir -p "$_t"
  _bionic_is_mnt "$_t" && return 0
  if mount "$@" "$_t"; then
    BIONIC_MOUNTED="$_t $BIONIC_MOUNTED"
  else
    bionic_say "mount $* $_t failed"
    return 1
  fi
}

bionic_logd_start() {
  [ "$BIONIC_LOGD" = 1 ] || return 0
  if [ -S "$BIONIC_SOCK" ]; then
    bionic_say "logd: $BIONIC_SOCK exists already, psl-logd not started"
    return 0
  fi
  mkdir -p /dev/socket
  : > "$BIONIC_TMP/logcat.txt"
  # liblog writes with MSG_DONTWAIT-like non-blocking sends: with the kernel default of 10
  # queued datagrams per unix socket a burst of messages is dropped. Android's init.rc sets
  # 600; the value is taken when psl-logd creates its socket.
  [ -w /proc/sys/net/unix/max_dgram_qlen ] && [ "$(cat /proc/sys/net/unix/max_dgram_qlen)" -lt 600 ] &&
    echo 600 > /proc/sys/net/unix/max_dgram_qlen
  "$BIONIC_ROOT/psl/bin/psl-logd" "$BIONIC_SOCK" "$BIONIC_TMP/logcat.txt" 2>> "$BIONIC_TMP/logd.err" < /dev/null &
  BIONIC_LOGD_PID=$!
  _i=0
  while [ ! -S "$BIONIC_SOCK" ] && [ "$_i" -lt 200 ]; do
    usleep 10000
    _i=$((_i + 1))
  done
  [ -S "$BIONIC_SOCK" ] || bionic_say "logd: $BIONIC_SOCK did not appear ($(cat "$BIONIC_TMP/logd.err" 2>/dev/null))"
}

bionic_logd_stop() {
  [ -n "$BIONIC_LOGD_PID" ] || return 0
  usleep 100000                         # let psl-logd read the last datagrams
  kill "$BIONIC_LOGD_PID" 2>/dev/null
  wait "$BIONIC_LOGD_PID" 2>/dev/null
  BIONIC_LOGD_PID=""
  rm -f "$BIONIC_SOCK"
}

# bionic_setup: mounts + psl-logd; returns non-zero if the root cannot be used
bionic_setup() {
  if [ ! -x "$BIONIC_ROOT/system/bin/linker64" ]; then
    bionic_say "no bionic root at $BIONIC_ROOT"
    return 1
  fi
  mkdir -p "$BIONIC_TMP"
  _bionic_mount /proc -t proc proc || return 1
  _bionic_mount /sys -o rbind /sys || return 1
  _bionic_mount /dev -o rbind /dev || return 1
  _bionic_mount /tmp -t tmpfs -o mode=1777 tmpfs || return 1
  rm -f "$BIONIC_ROOT/tmp/props.log"
  bionic_logd_start
  return 0
}

# bionic_teardown: stop psl-logd, keep the props log, undo our mounts (innermost first)
bionic_teardown() {
  bionic_logd_stop
  if [ -f "$BIONIC_ROOT/tmp/props.log" ]; then
    cp "$BIONIC_ROOT/tmp/props.log" "$BIONIC_TMP/props.log"
  else
    : > "$BIONIC_TMP/props.log"
  fi
  for _t in $BIONIC_MOUNTED; do
    umount -l "$_t" 2>/dev/null || bionic_say "umount $_t failed"
  done
  BIONIC_MOUNTED=""
}

# bionic_run PROG [ARGS...]: PROG and ARGS are paths inside the root. stdin/stdout/stderr and
# the exit status are the program's. The environment is inherited (e.g. PSL_DN_* for the
# difftest runner) except LD_LIBRARY_PATH; PATH=/system/bin; LD_PRELOAD per psl.bionic.props.
bionic_run() {
  case "$BIONIC_PROPS" in
    off) env -u LD_LIBRARY_PATH -u LD_PRELOAD -u PSL_PROPS_FILE -u PSL_PROPS_LOG PATH=/system/bin \
           chroot "$BIONIC_ROOT" "$@" ;;
    log) env -u LD_LIBRARY_PATH -u PSL_PROPS_FILE PATH=/system/bin LD_PRELOAD=/system/lib64/libpslprops.so \
           PSL_PROPS_LOG=/tmp/props.log chroot "$BIONIC_ROOT" "$@" ;;
    *)   env -u LD_LIBRARY_PATH PATH=/system/bin LD_PRELOAD=/system/lib64/libpslprops.so \
           PSL_PROPS_FILE="$BIONIC_PROPS" PSL_PROPS_LOG=/tmp/props.log chroot "$BIONIC_ROOT" "$@" ;;
  esac
}

# bionic_alias SRC DST: make DST (inside the root) a hard link (or copy) of SRC, so that a
# program runs under the path DST (/proc/self/exe; the vendor LiteRPC library puts the program
# path into client endpoint names). DST's directory must be listed in ld.config.txt
# (/system/bin/, /payload/bin/) or the linker warns and uses its built-in default paths.
bionic_alias() {
  [ "$1" = "$2" ] && return 0
  mkdir -p "$BIONIC_ROOT$(dirname "$2")"
  rm -f "$BIONIC_ROOT$2"
  ln "$BIONIC_ROOT$1" "$BIONIC_ROOT$2" 2>/dev/null || cp -p "$BIONIC_ROOT$1" "$BIONIC_ROOT$2"
}

# bionic_report: liblog messages and property queries of the last run, on stderr
bionic_report() {
  if [ -s "$BIONIC_TMP/logcat.txt" ]; then
    sed 's/^/bionic: logcat: /' "$BIONIC_TMP/logcat.txt" >&2
  elif [ "$BIONIC_LOGD" = 1 ]; then
    bionic_say "logcat: (no liblog messages)"
  fi
  if [ -s "$BIONIC_TMP/props.log" ]; then
    sed 's/^/bionic: prop: /' "$BIONIC_TMP/props.log" >&2
  elif [ "$BIONIC_PROPS" != off ]; then
    bionic_say "prop: (no __system_property_get calls)"
  fi
}
