#!/usr/bin/env bash
# svc-unit: build and run the host unit tests of the SERVICES modules of vivian-ep
# (and of the CORE modules vivian-hdma, stage B6, and vivian-boot, stage B7)
# with plain gcc (ASan + UBSan) in the stage-B tool container. No QEMU involved.
#
#   qemu/test/svc-unit/run.sh                 # modules from the main overlay
#   SVCU_OVERLAY=qemu/wip/services/overlay qemu/test/svc-unit/run.sh
#   SVCU_LOG=logs/p1-dm-services-svcunit.log  # also tee the output there
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STAGEB="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=../../../env.sh
source "$STAGEB/env.sh"
OVL_REL="${SVCU_OVERLAY:-qemu/overlay}"
case "$OVL_REL" in /*) OVL_REL="${OVL_REL#"$STAGEB"/}" ;; esac
[ -f "$STAGEB/$OVL_REL/hw/misc/vivian/vivian-lq.c" ] || die "no vivian sources under $OVL_REL"
read -r -d '' SCRIPT <<'EOS' || true
set -euo pipefail
V=/stageb/$OVL_REL/hw/misc/vivian
T=/stageb/qemu/test/svc-unit
B=/tmp/svcu-build
mkdir -p $B
echo "svc-unit: sources $V"
sha256sum $V/vivian-literpc.c $V/vivian-svc-tracking.c $V/vivian-svc-simctl.c $V/vivian-lq.c \
          $V/vivian-svc-sensor.c $V/vivian-hdma.c $V/vivian-boot.c \
          $V/vivian-log.c $V/vivian-hooks.c | sed 's#/stageb/##'
gcc -std=gnu11 -O1 -g -Wall -Wextra -Wno-unused-parameter -Wno-sign-compare \
    -Wno-missing-field-initializers -Werror \
    -fsanitize=address,undefined -fno-sanitize-recover=undefined -fno-omit-frame-pointer \
    -I$T/include -I$V -I$T $(pkg-config --cflags glib-2.0) \
    $T/test-services.c $T/test-sensor.c $T/test-hdma.c $T/test-boot.c $T/mock-env.c \
    $V/vivian-literpc.c $V/vivian-svc-tracking.c $V/vivian-svc-simctl.c $V/vivian-lq.c \
    $V/vivian-svc-sensor.c $V/vivian-hdma.c $V/vivian-boot.c \
    $V/vivian-log.c $V/vivian-hooks.c \
    $(pkg-config --libs glib-2.0) -lm -o $B/svc-unit
echo "svc-unit: built with gcc $(gcc -dumpversion) -fsanitize=address,undefined"
L=/stageb/out/p3/a/qtest/svcu              # unit-test transcripts (inspectable; P3 owner ref-a, was out/p1-dm-services/svcu)
mkdir -p $L
ASAN_OPTIONS=detect_leaks=1:abort_on_error=0 UBSAN_OPTIONS=print_stacktrace=1 \
    $B/svc-unit $L
EOS
if [ -n "${SVCU_LOG:-}" ]; then
  drun -e OVL_REL="$OVL_REL" -- bash -c "$SCRIPT" 2>&1 | tee "$STAGEB/$SVCU_LOG"
  exit "${PIPESTATUS[0]}"
fi
drun -e OVL_REL="$OVL_REL" -- bash -c "$SCRIPT"
