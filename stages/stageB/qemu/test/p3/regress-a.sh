#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# regress-a.sh - config (a) regression of a device-model build (owner ref-a, docs/p3-reference.md):
#   p10   P1-0 form: stock kernel + 13 stock modules, default bring-up payload, --icount --wait 140
#   scen  the P1 merge scenario run: + psl_copro_testctl, out/p3/a/payload/scenario,
#         psl.ut.wait=30 psl.ut.variant=static psl.ut.strace=0 (same as logs/p1-merge-scen-a.log)
#
#   QEMU_VOLUME=<vol> qemu/test/p3/regress-a.sh TAG
# Logs logs/p3-ref-a-regress-<TAG>-{p10,scen}.log with transcripts in out/p3/a/regress/<TAG>/.
# Compare two tags with:  qemu/test/p3/regress-a.sh --compare TAG_A TAG_B
#   serial logs without the '# ' header and the '[bringup]' trailer must be byte-identical; the
#   transcripts are compared byte for byte and, if different, line-diffed (intended additions
#   such as lsha= are reported, not hidden).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../../env.sh"
A=$OUT_DIR/p3/a
if [ "${1:-}" = --compare ]; then
  ta=${2:?}; tb=${3:?}; rc=0
  for k in p10 scen; do
    la=$LOG_DIR/p3-ref-a-regress-$ta-$k.log lb=$LOG_DIR/p3-ref-a-regress-$tb-$k.log
    if cmp -s <(grep -av -e '^# ' -e '^\[bringup\]' "$la") <(grep -av -e '^# ' -e '^\[bringup\]' "$lb"); then
      echo "$k serial: IDENTICAL ($(grep -avc -e '^# ' -e '^\[bringup\]' "$la") lines)"
    else
      echo "$k serial: DIFFERENT"; rc=1
      diff <(grep -av -e '^# ' -e '^\[bringup\]' "$la") <(grep -av -e '^# ' -e '^\[bringup\]' "$lb") | head -20
    fi
    tra=$A/regress/$ta/$k.transcript trb=$A/regress/$tb/$k.transcript
    if cmp -s "$tra" "$trb"; then
      echo "$k transcript: IDENTICAL ($(wc -l < "$tra" | tr -d ' ') lines, sha256 $(shasum -a 256 "$tra" | cut -c1-16))"
    else
      echo "$k transcript: DIFFERENT ($(diff "$tra" "$trb" | grep -c '^[<>]') changed lines):"
      diff "$tra" "$trb" | head -40
      rc=1
    fi
  done
  exit $rc
fi
TAG=${1:?usage: regress-a.sh TAG | --compare TAG_A TAG_B}
VOL=${QEMU_VOLUME:-psl-stageb-qemu}
mkdir -p "$A/regress/$TAG"
cd "$STAGEB_DIR"
bash stock/bringup/run-stock.sh --icount --wait 140 --log "p3-ref-a-regress-$TAG-p10" \
  --workdir "$A/work/regress-$TAG-p10" --qemu-volume "$VOL" \
  --transcript "$A/regress/$TAG/p10.transcript" > /dev/null 2>&1 &
p1=$!
bash stock/bringup/run-stock.sh --icount --log "p3-ref-a-regress-$TAG-scen" \
  --workdir "$A/work/regress-$TAG-scen" --qemu-volume "$VOL" --modules "$A/payload/modules-a.list" \
  --payload "$A/payload/scenario" --append "psl.ut.wait=30 psl.ut.variant=static psl.ut.strace=0" \
  --transcript "$A/regress/$TAG/scen.transcript" > /dev/null 2>&1 &
p2=$!
r1=0 r2=0
wait $p1 || r1=$?
wait $p2 || r2=$?
rm -f "$A/work/regress-$TAG-p10/initramfs.cpio.gz" "$A/work/regress-$TAG-scen/initramfs.cpio.gz"
grep -a -h '^\[bringup\] verdict\|^\[bringup\] transcript\|^# qemu' "$LOG_DIR/p3-ref-a-regress-$TAG-p10.log" "$LOG_DIR/p3-ref-a-regress-$TAG-scen.log"
echo "p10 rc=$r1 scen rc=$r2"
[ "$r1" = 0 ] && [ "$r2" = 0 ]
