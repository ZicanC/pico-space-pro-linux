#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# run-selftest.sh - CI-style acceptance self-test of qemu/test/tnorm.py and tdiff.py
# (device-spec.md section 14.3; docs/transcript-v2.md section 8).
#
#   qemu/test/tools-selftest/run-selftest.sh [--host-only] [--log NAME]
#
# Runs selftest.py (synthetic pairs that must compare equal / different / fail, plus tnorm unit
# checks) with the host python3 and, unless --host-only, inside psl-stageb-base:1 (Debian python3).
# Log: logs/<NAME>.log (default p1-tools-selftest). Exit 0 only if every run passed.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../../env.sh
source "$HERE/../../../env.sh"

HOST_ONLY=0 NAME=p1-tools-selftest
while [ $# -gt 0 ]; do
  case "$1" in
    --host-only) HOST_ONLY=1; shift ;;
    --log) NAME=$2; shift 2 ;;
    -h|--help) sed -n '3,12p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done
LOG="$LOG_DIR/$NAME.log"
rc_all=0
{
  echo "# run-selftest.sh $(date -u +%FT%TZ)"
  echo "# tnorm.py sha256 $(shasum -a 256 "$HERE/../tnorm.py" | cut -c1-16)  tdiff.py sha256 $(shasum -a 256 "$HERE/../tdiff.py" | cut -c1-16)  cases $(ls "$HERE/cases" | wc -l | tr -d ' ')"
} > "$LOG"

run_one() {   # label, command...
  local label=$1; shift
  echo "## $label: $*" >> "$LOG"
  set +e
  "$@" >> "$LOG" 2>&1
  local rc=$?
  set -e
  echo "## $label: exit $rc" >> "$LOG"
  [ "$rc" = 0 ] || rc_all=1
  log "$label: exit $rc"
}

run_one host python3 -I "$HERE/selftest.py"
if [ "$HOST_ONLY" = 0 ]; then
  run_one container drun -- python3 -I /stageb/qemu/test/tools-selftest/selftest.py --tools /stageb/qemu/test
fi
echo "# verdict: $([ "$rc_all" = 0 ] && echo PASS || echo FAIL)" >> "$LOG"
grep -E '^(# [0-9]+ checks|## .*exit|# verdict)' "$LOG" >&2
exit "$rc_all"
