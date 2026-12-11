#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# b8-sensor-demo.sh - stage B8, reference configuration a: stock GKI kernel + the 13 modules of
# the P0 run + stock copro_common, copro_sensor, copro_als (run-stock.sh --sensor) on vivian-ep,
# deterministic recipe (--icount), payload = userspace/sensor-tests/sensor-smoke.
#
#   stock/bringup/b8-sensor-demo.sh [--noals] [--log NAME] [--smoke-args 'ARGS'] [run-stock options]
#
#   --noals            do not load copro_als (sensor-smoke --no-als)
#   --log NAME         logs/<NAME>.log (default b8-sensor-demo-a); transcript in out/bringup/<NAME>/
#   --smoke-args ARGS  arguments of sensor-smoke (default: --wait 60 --probe-unaligned)
# Other options go to run-stock.sh (e.g. --device-props sensor-flick=ap, --topo 2).
# Verdict PASS needs the lines "sensor-smoke: N checks, 0 failed" and "psl-init: done".
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../env.sh
source "$HERE/../../env.sh"
SENSOR=--sensor LOGN=b8-sensor-demo-a SARGS="--wait 60 --probe-unaligned" REST=()
while [ $# -gt 0 ]; do
  case "$1" in
    --noals) SENSOR=--sensor=noals; shift ;;
    --log) LOGN=$2; shift 2 ;;
    --smoke-args) SARGS=$2; shift 2 ;;
    -h|--help) sed -n '3,15p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) REST+=("$1"); shift ;;
  esac
done
[ "$SENSOR" = --sensor ] || case " $SARGS " in *" --no-als "*) ;; *) SARGS+=" --no-als" ;; esac
BIN=$OUT_DIR/b8/sensor-smoke/bin/sensor-smoke
if [ ! -x "$BIN" ] || [ "$STAGEB_DIR/userspace/sensor-tests/sensor-smoke.c" -nt "$BIN" ]; then
  bash "$STAGEB_DIR/userspace/sensor-tests/build-smoke.sh" >&2
fi
PL=$OUT_DIR/b8/sensor-smoke/payload
rm -rf "$PL"; mkdir -p "$PL/bin"
cp "$HERE/payload-sensor/run.sh" "$PL/run.sh"
cp "$BIN" "$PL/bin/sensor-smoke"
cd "$STAGEB_DIR"
exec bash stock/bringup/run-stock.sh --icount "$SENSOR" --payload "$PL" --log "$LOGN" --timeout 900 \
  --append "psl.sns.args=$(printf '%s' "$SARGS" | tr ' ' '+')" \
  --expect 'sensor-smoke: [0-9]+ checks, 0 failed' ${REST[@]+"${REST[@]}"}
