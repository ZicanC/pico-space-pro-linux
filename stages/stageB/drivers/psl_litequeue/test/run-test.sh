#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# run-test.sh [--variant base|debug|stock] [--no-icount] [--suffix S] CASE - one QEMU run of the
# psl_litequeue unit tests (build first: build-test.sh). Log: logs/p1-drv-lq-<variant>-<CASE>.log
# (stock/bringup runner format; verdict PASS needs "LQ-TEST: PASS", "lqtest: done" and, except for
# basic on the debug kernel, "lqtest: kernel-log problems: 0").
#
# CASE             liteipc        lq_test arguments            expectation
#   basic          mock ok        basic                        full ABI / lifetime test (keeps an
#                                                               AP queue mapped across PCI remove)
#   basic-strict   mock ok        basic strict                 same, AP mapping dropped before the
#                                                               removal; kernel log must be clean
#   noap-none      mock none      noap 51 -110 (ETIMEDOUT)     51 x 1.5 s, online without AP
#   noap-badtype   mock badtype   noap 51 -110                 replies with type != 1 ignored
#   noap-badid     mock badid     noap 51 -110                 replies with another msg_id ignored
#   noap-short     mock short     noap 51 -110                 4-word replies ignored
#   noap-fail      mock fail      noap 1 -5 (EIO)              result code 2: no retry
#   noap-sendfail  mock sendfail  noap 51 -11 (EAGAIN)         send error: 500 ms pause, retry
#   noap-stub      stub           noap 0 -38 (ENOSYS)          interface-phase psl_liteipc stub
#   noap-nocma     mock ok        noap 0 -12 (ENOMEM)          no cma=64M: the 16 MiB buffer fails
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../../env.sh
source "$HERE/../../../env.sh"
T="$OUT_DIR/p1-drv-lq"

VARIANT=base ICOUNT=(--icount) SUFFIX=""
while [ $# -gt 1 ]; do
  case "$1" in
    --variant) VARIANT=$2; shift 2 ;;
    --suffix) SUFFIX=$2; shift 2 ;;
    --no-icount) ICOUNT=(); shift ;;
    *) break ;;
  esac
done
CASE=${1:?usage: run-test.sh [--variant base|debug|stock] [--no-icount] CASE}
case "$CASE" in
  basic)         list=mock reply=ok       args="lqtest.mode=basic" ;;
  basic-strict)  list=mock reply=ok       args="lqtest.mode=basic lqtest.attempts=strict" ;;
  noap-none)     list=mock reply=none     args="lqtest.mode=noap lqtest.attempts=51 lqtest.result=-110" ;;
  noap-badtype)  list=mock reply=badtype  args="lqtest.mode=noap lqtest.attempts=51 lqtest.result=-110" ;;
  noap-badid)    list=mock reply=badid    args="lqtest.mode=noap lqtest.attempts=51 lqtest.result=-110" ;;
  noap-short)    list=mock reply=short    args="lqtest.mode=noap lqtest.attempts=51 lqtest.result=-110" ;;
  noap-fail)     list=mock reply=fail     args="lqtest.mode=noap lqtest.attempts=1 lqtest.result=-5" ;;
  noap-sendfail) list=mock reply=sendfail args="lqtest.mode=noap lqtest.attempts=51 lqtest.result=-11" ;;
  noap-stub)     list=stub reply=-        args="lqtest.mode=noap lqtest.attempts=0 lqtest.result=-38" ;;
  noap-nocma)    list=mock reply=ok       args="lqtest.mode=noap lqtest.attempts=0 lqtest.result=-12" ;;
  *) die "unknown case $CASE" ;;
esac
src="$T/lists/$VARIANT-$list.list"
[ -f "$src" ] || die "missing $src (run build-test.sh $VARIANT)"
name="p1-drv-lq-$VARIANT-$CASE"
[ ${#ICOUNT[@]} -eq 0 ] && name+="-noicount"
name+="$SUFFIX"
work="$T/run/$name"
mkdir -p "$work"
sed "s/@REPLY@/$reply/" "$src" > "$work/modules.list"

common=(${ICOUNT[@]+"${ICOUNT[@]}"} --modules "$work/modules.list" --payload "$T/payload"
        --workdir "$work" --log "$name" --transcript none
        --append "$([ "$CASE" = noap-nocma ] || echo "cma=64M ")$args"
        --expect '^LQ-TEST: PASS' --expect '^lqtest: done')
# clean kernel log required everywhere except "basic" on the debug kernel: that case keeps an
# AP queue mapped across the PCI removal, DMA-API debug then reports the buffer (README 4.1)
if [ "$CASE" != basic ] || [ "$VARIANT" != debug ]; then
  common+=(--expect '^lqtest: kernel-log problems: 0$')
fi
if [ "$VARIANT" = stock ]; then
  exec bash "$STAGEB_DIR/stock/bringup/run-stock.sh" "${common[@]}" --timeout 900
else
  exec bash "$STAGEB_DIR/stock/bringup/run-mainline.sh" --variant "$VARIANT" "${common[@]}" \
    --timeout "$([ "$VARIANT" = debug ] && echo 1800 || echo 600)"
fi
