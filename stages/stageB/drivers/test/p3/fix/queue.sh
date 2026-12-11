#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
# queue.sh - run several fix tests ("CFG PAYLOAD [SCEN]" each) with at most J in parallel
# (default 4): drivers/test/p3/fix/queue.sh [-j J] "b boot bootstall2600" "c apmap" ...
# Each job: drivers/test/p3/fix/run-fix.sh; runner output out/p3/fix/runner-<name>.txt.
set -uo pipefail
S="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
J=4
[ "${1:-}" = -j ] && { J=$2; shift 2; }
for job in "$@"; do
  set -- $job
  name="$1-$2"; [ -z "${3:-}" ] || name="$name-$3"; [ -z "${FIX_TAG:-}" ] || name="$name-$FIX_TAG"
  bash "$S/drivers/test/p3/fix/run-fix.sh" "$@" > "$S/out/p3/fix/runner-$name.txt" 2>&1 &
  while [ "$(jobs -rp | wc -l)" -ge "$J" ]; do sleep 2; done
done
wait
