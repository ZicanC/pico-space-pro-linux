#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
#
# B8 run name "cli-timesync": the patched "copro-cli timesync" against the time-sync driver
# (netlink protocol 31 + /dev/copro_ts) and the device model's sync-pulse peer
# (docs/b8-timesync-spec.md 4, 5). Composed over the base payload out/userspace/payload/b8.
# The AP side of a pulse (its counter tick) comes from the model: this script asks for it over
# sim_ctl (sensor-abi --simctl 'tsync ...') and feeds it to copro-cli, which writes it to
# /dev/copro_ts and prints the resulting offset push.
#
#   part "relative" (always): 6 x 'tsync pulse'; pulse times depend on guest timing, so copro-cli
#       runs with --norm and prints per push "ok" / the violated invariant (spec 5.4). The first
#       pulse after the module was loaded is not expected to pair on the stock module (spec 3.5 Q1).
#   part "absolute" (only with psl.ut.tsync_t0=<virtual ms>): 'tsync reset', 'tsync arm T0 1000 5',
#       ticks from 'tsync get <seq>'; values only depend on T0 and the peer parameters, so the raw
#       push values are printed and are byte-identical between the configurations. T0 must lie
#       after this payload starts on every configuration ('late' otherwise: the part fails).
# Kernel command line: psl.ut.tsync_t0=MS, psl.ut.tsync_args=ARG[,ARG..] (extra copro-cli timesync
#   arguments for both parts, e.g. --ppm,0), psl.ut.wait, psl.ut.cli_timeout (default 120).
# Sections: UT ENV, UT CLI, UT CLI-STDERR. Last line "cli-timesync: N push(es) ok, M bad, K none".
. /payload/common.sh
CLI=/payload/bin/copro-cli-b8
SA=/payload/bin/sensor-abi
CT=$(ut_arg psl.ut.cli_timeout 120)
T0=$(ut_arg psl.ut.tsync_t0 "")
EXTRA=$(ut_arg psl.ut.tsync_args "" | tr ',' ' ')
READY=$UT_TMP/ready
FIFO=$UT_TMP/ticks
ERR=$UT_TMP/cli.err

ut_env "cli-timesync t0=$T0 args=$EXTRA"
ut_wait_devices
psl-waitfor /dev/copro_ts "$UT_WAIT" || true
simctl() { "$SA" --simctl "$1" 2>> "$ERR"; }

# start_cli <copro-cli timesync arguments...>: background, ticks on fd 3
start_cli() {
  echo "\$ copro-cli timesync $*"
  rm -f "$READY" "$FIFO"
  mkfifo "$FIFO"
  # shellcheck disable=SC2086
  timeout "$CT" "$CLI" timesync --ticks-stdin --ready "$READY" "$@" $EXTRA < "$FIFO" > "$UT_TMP/ts.out" 2>> "$ERR" &
  pid=$!
  exec 3> "$FIFO"
  w=0
  while [ ! -e "$READY" ] && [ "$w" -lt 300 ] && kill -0 "$pid" 2> /dev/null; do usleep 100000; w=$((w + 1)); done
  [ -e "$READY" ] || echo "(copro-cli did not register)"
}
finish_cli() {
  exec 3>&-
  wait "$pid"
  rc=$?
  cat "$UT_TMP/ts.out"
  echo "rc=$rc"
}

: > "$ERR"
{
  echo "\$ simctl tsync on -> $(simctl 'tsync on')"
  if [ -n "$T0" ]; then
    echo "# part absolute: t0=$T0 ms, period 1000 ms, 5 pulses"
    echo "\$ simctl tsync reset -> $(simctl 'tsync reset')"
    start_cli --timeout-ms 1000
    armed=$(simctl "tsync arm $T0 1000 5")
    echo "\$ simctl tsync arm $T0 1000 5 -> $armed"
    k=0
    while [ "$k" -lt 5 ] && [ "$armed" = ok ]; do
      # No polling: how often 'tsync get' had to be repeated would depend on the kernel's
      # timing and show up in the device transcript. Ask the model for its counter once
      # ('tsync now', period 52 ns), sleep until 50 ms after pulse k, then one 'tsync get'
      # (up to 20 more tries, 100 ms apart, should the sleep come back early).
      now=$(simctl 'tsync now' | cut -d' ' -f2)
      due=$(( (T0 + k * 1000 + 50) * 1000000 / 52 ))
      case "$now" in ''|*[!0-9]*) now=$due ;; esac
      [ "$now" -ge "$due" ] || usleep $(( (due - now) * 52 / 1000 ))
      w=0 r=none
      while [ "$w" -lt 20 ]; do
        r=$(simctl "tsync get $k")
        case "$r" in ok*) break ;; esac
        usleep 100000; w=$((w + 1))
      done
      echo "\$ simctl tsync get $k -> $r"
      case "$r" in ok*) usleep 50000; echo "$r" | cut -d' ' -f3 >&3 ;; esac
      k=$((k + 1))
    done
    finish_cli
  fi
  echo "# part relative: 6 pulses, normalised"
  start_cli --norm --timeout-ms 1000
  k=0
  while [ "$k" -lt 6 ]; do
    r=$(simctl 'tsync pulse')
    echo "\$ simctl tsync pulse -> ${r%% *}"
    case "$r" in ok*) usleep 100000; echo "$r" | cut -d' ' -f3 >&3 ;; esac
    usleep 1200000
    k=$((k + 1))
  done
  finish_cli
  echo "\$ simctl tsync off -> $(simctl 'tsync off')"
} > "$UT_TMP/cli.txt"
ut_section CLI "$UT_TMP/cli.txt"
ut_section CLI-STDERR "$ERR"
nok=$(grep -cE '^push [0-9]+ (ok|copro_offset=)' "$UT_TMP/cli.txt")
nbad=$(grep -c '^push [0-9]* BAD' "$UT_TMP/cli.txt")
nnone=$(grep -c '^push [0-9]* none' "$UT_TMP/cli.txt")
echo "cli-timesync: $nok push(es) ok, $nbad bad, $nnone none"
[ "$nok" -ge 3 ] && [ "$nbad" = 0 ] && ! grep -q '^rc=[1-9]' "$UT_TMP/cli.txt"
