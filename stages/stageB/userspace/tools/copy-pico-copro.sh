#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# copy-pico-copro.sh - (re)create the baseline copy userspace/pico-copro/ from
# WORK/pico-copro and write SOURCE.txt (origin + sha256 of every copied file).
#
#   userspace/tools/copy-pico-copro.sh [--check | --check-origin]
#
# --check: do not copy; verify that the copy still matches SOURCE.txt (exit 1 on any
#          difference). The copy is the pinned P3 baseline: files of the origin that
#          have moved on since the copy are listed as a note and do not fail the check
#          (the origin is developed further; what stage B needs from it arrives as
#          patches in userspace/pico-copro-patches/, see its README).
# --check-origin: as --check, but a changed origin is a failure too (exit 1).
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

if [ "${1:-}" = --check ] || [ "${1:-}" = --check-origin ]; then
  bad=0 moved=0
  while read -r h s f; do
    case "$h" in '#'*|'') continue ;; esac
    [ "$(sha "$DST/$f")" = "$h" ] || { echo "copy differs from SOURCE.txt: $f"; bad=1; }
    if [ ! -f "$SRC/$f" ] || [ "$(sha "$SRC/$f")" != "$h" ]; then
      moved=$((moved + 1))
      if [ "$1" = --check-origin ]; then echo "origin changed since copy: $f"; bad=1
      else echo "note: origin has moved on since the copy (baseline stays pinned): $f"; fi
    fi
  done < "$DST/SOURCE.txt"
  if [ "$bad" = 0 ]; then
    if [ "$moved" = 0 ]; then echo "pico-copro copy: ${#FILES[@]} files match SOURCE.txt and origin"
    else echo "pico-copro copy: ${#FILES[@]} files match SOURCE.txt (pinned baseline; $moved origin files have moved on)"; fi
  fi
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
  echo "# origin: WORK/pico-copro (WORK = $(basename "$PSL_WORK")), not a git checkout"
  echo "# copied: $(date -u +%FT%TZ) by userspace/tools/copy-pico-copro.sh"
  echo "# Baseline copies with documentation and header comments updated. Code fixes are separate patches in"
  echo "# ../pico-copro-patches/, applied at build time with PICO_PATCHES=1 (userspace/build.sh)."
  echo "# Not copied (copro-sim / LD_PRELOAD shim harness, not used natively):"
  echo "#   difftest/{sim.c,shim.c,proto.h,run.sh,difftest.sh,README.md}, difftest/out/{*.err,*.transcript,diff.*}"
  echo "# difftest/out/{vendor,mine}.out = the earlier copro-sim difftest API outputs (reference format)."
  echo "# format: sha256  bytes  path"
  for f in "${FILES[@]}"; do printf '%s  %s  %s\n' "$(sha "$SRC/$f")" "$(size "$SRC/$f")" "$f"; done
} > "$DST/SOURCE.txt"
for f in "${FILES[@]}"; do cmp -s "$SRC/$f" "$DST/$f" || die "copy differs: $f"; done
log "copied ${#FILES[@]} files to $DST (SOURCE.txt written)"
