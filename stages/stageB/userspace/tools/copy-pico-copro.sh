#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# copy-pico-copro.sh - (re)create the baseline copy userspace/pico-copro/ from
# WORK/pico-copro and write SOURCE.txt (origin + sha256 of every copied file).
#
#   userspace/tools/copy-pico-copro.sh [--check]
#
# --check: do not copy; verify that the copy still matches SOURCE.txt and the
#          origin (exit 1 on any difference).
# The copy is never edited: fixes are patches in userspace/pico-copro-patches/.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../env.sh
source "$HERE/../../env.sh"
SRC=$PSL_WORK/pico-copro
DST=$STAGEB_DIR/userspace/pico-copro

FILES=(Makefile README.md
       include/litequeue.h include/literpc.h include/pico_copro.h
       src/common.c src/internal.h src/litequeue.c src/literpc.c src/sensor.c src/timesync.c src/tracking.c
       tests/test_host.c tools/copro-cli.c
       difftest/driver.c difftest/mini.h difftest/crt_bionic.c
       difftest/out/vendor.out difftest/out/mine.out)

sha() { shasum -a 256 "$1" | cut -d' ' -f1; }
size() { wc -c < "$1" | tr -d ' '; }

if [ "${1:-}" = --check ]; then
  bad=0
  while read -r h s f; do
    case "$h" in '#'*|'') continue ;; esac
    [ "$(sha "$DST/$f")" = "$h" ] || { echo "copy differs from SOURCE.txt: $f"; bad=1; }
    [ "$(sha "$SRC/$f")" = "$h" ] || { echo "origin changed since copy: $f"; bad=1; }
  done < "$DST/SOURCE.txt"
  [ "$bad" = 0 ] && echo "pico-copro copy: ${#FILES[@]} files match SOURCE.txt and origin"
  exit "$bad"
fi

[ -d "$SRC" ] || die "origin not found: $SRC"
mkdir -p "$DST"
for f in "${FILES[@]}"; do
  mkdir -p "$DST/$(dirname "$f")"
  cp -p "$SRC/$f" "$DST/$f"
done
{
  echo "# SOURCE.txt - provenance of userspace/pico-copro (stage B P1, key userspace)"
  echo "# origin: WORK/pico-copro (WORK = $(basename "$PSL_WORK")), local research code, not a git checkout"
  echo "# copied: $(date -u +%FT%TZ) by userspace/tools/copy-pico-copro.sh"
  echo "# Byte-identical copies, kept UNMODIFIED as the P3 baseline. Fixes are separate patches in"
  echo "# ../pico-copro-patches/, applied at build time with PICO_PATCHES=1 (userspace/build.sh)."
  echo "# Not copied (copro-sim / LD_PRELOAD shim harness, not used natively):"
  echo "#   difftest/{sim.c,shim.c,proto.h,run.sh,difftest.sh,README.md}, difftest/out/{*.err,*.transcript,diff.*}"
  echo "# difftest/out/{vendor,mine}.out = the earlier copro-sim difftest API outputs (reference format)."
  echo "# format: sha256  bytes  path"
  for f in "${FILES[@]}"; do printf '%s  %s  %s\n' "$(sha "$SRC/$f")" "$(size "$SRC/$f")" "$f"; done
} > "$DST/SOURCE.txt"
for f in "${FILES[@]}"; do cmp -s "$SRC/$f" "$DST/$f" || die "copy differs: $f"; done
log "copied ${#FILES[@]} files to $DST (SOURCE.txt written)"
