#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# p3-payload.sh - the frozen P3 payload snapshot out/p3/a/payload (shared by configurations a, b, c;
# docs/p3-reference.md §4/§11.4, docs/p3-fixes.md §1.4). Owner: finalize (called by run-all.sh).
#
#   scripts/p3-payload.sh check            verify the snapshot against its four manifests
#                                          (payload.sha256, payload-abi-common.sha256,
#                                          payload-abi-lr19.sha256, payload-scenario-vendor-sysext.sha256)
#   scripts/p3-payload.sh rebuild          re-assemble the snapshot from the build outputs and
#                                          compare it with the previous manifest (if any):
#       1. copy out/userspace/payload/{scenario,abi,cli}, out/bionic/payload-scenario (-> scenario-vendor),
#          out/drivers/stock/psl_copro_testctl/psl_copro_testctl.ko, out/userspace/BUILDINFO.txt,
#          out/bionic/root/MANIFEST.txt; modules-a.list = the default stock module list of
#          stock/bringup/run-stock.sh (taken from a --dry-run) + the testctl line
#       2. qemu/test/p3/build-p3-payload.sh    (cli-ref + p3-simctl, ref-a)
#       3. qemu/test/p3/build-abi-common.sh    (abi-common, p3-ab)
#       4. qemu/test/p3/build-fix-payload.sh   (driver-native x3 with step15r, abi-lr19,
#                                               scenario-vendor-sysext, all manifests; fix)
#       When every booted file is byte-identical to the previous snapshot, the previous manifests and
#       documentation files are put back (the snapshot identity, recorded in the run dirs, is kept).
#   scripts/p3-payload.sh compare OLD NEW  compare two payload.sha256 manifests file by file
#
# Prerequisites of rebuild: userspace/build.sh, userspace/bionic/build-root.sh, drivers/build.sh stock,
# stock/stubs/build-stubs.sh, the DTBs (dry run of run-stock.sh builds an initramfs).
# Note: the payload root files BUILDINFO.userspace.txt / MANIFEST.bionic.txt are documentation, not
# part of any initramfs; only the sub-directories are booted.
# The snapshot contains stock files (bionic libraries): never distribute out/p3/a/payload.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../env.sh
source "$HERE/../env.sh"
A=$OUT_DIR/p3/a
P=$A/payload
MANIFESTS=(payload.sha256 payload-abi-common.sha256 payload-abi-lr19.sha256 payload-scenario-vendor-sysext.sha256)
DIRS=(. abi-common abi-lr19 scenario-vendor-sysext)

check() {
  local i m d n bad=0 tot=0
  [ -d "$P" ] || { echo "p3-payload: no snapshot $P"; return 1; }
  for i in 0 1 2 3; do
    m=$A/${MANIFESTS[$i]} d=$P/${DIRS[$i]}
    [ -f "$m" ] || { echo "p3-payload: manifest missing: ${m#"$STAGEB_DIR"/}"; bad=1; continue; }
    n=$(grep -c . "$m")
    if (cd "$d" && shasum -a 256 -c --quiet "$m") > /dev/null 2>&1; then
      echo "p3-payload: ${MANIFESTS[$i]}: $n files OK  (manifest sha256 $(shasum -a 256 "$m" | cut -c1-16))"
    else
      echo "p3-payload: ${MANIFESTS[$i]}: MISMATCH"; (cd "$d" && shasum -a 256 -c "$m" 2>&1 | grep -v ': OK$' | head -20); bad=1
    fi
    tot=$((tot + n))
  done
  # every file of the snapshot must be listed in the whole-snapshot manifest
  local extra
  extra=$(cd "$P" && find . -type f | LC_ALL=C sort | comm -23 - <(sed 's/^[0-9a-f]*  //' "$A/payload.sha256" | LC_ALL=C sort) | head -5)
  [ -z "$extra" ] || { echo "p3-payload: files not in payload.sha256: $extra"; bad=1; }
  [ "$bad" = 0 ] && echo "p3-payload: snapshot verified ($tot manifest lines)"
  return $bad
}

compare() {   # OLD NEW
  python3 -I - "$1" "$2" <<'EOF'
import sys
def load(p):
    d = {}
    for line in open(p):
        line = line.rstrip('\n')
        if not line: continue
        h, f = line.split('  ', 1)
        d[f] = h
    return d
a, b = load(sys.argv[1]), load(sys.argv[2])
same = [f for f in a if f in b and a[f] == b[f]]
diff = [f for f in a if f in b and a[f] != b[f]]
only_a = [f for f in a if f not in b]; only_b = [f for f in b if f not in a]
booted = lambda f: not f.startswith('./BUILDINFO') and not f.startswith('./MANIFEST')
print(f"p3-payload compare: {len(same)} identical, {len(diff)} different, {len(only_a)} only old, {len(only_b)} only new")
for f in diff: print(f"  DIFFERENT {f}{'' if booted(f) else '  (documentation file, not booted)'}")
for f in only_a: print(f"  ONLY-OLD  {f}")
for f in only_b: print(f"  ONLY-NEW  {f}")
bad = [f for f in diff + only_a + only_b if booted(f)]
print(f"p3-payload compare: booted files {'IDENTICAL' if not bad else 'DIFFERENT (%d)' % len(bad)}")
sys.exit(1 if bad else 0)
EOF
}

rebuild() {
  local u=$OUT_DIR/userspace b=$OUT_DIR/bionic t=$OUT_DIR/drivers/stock/psl_copro_testctl/psl_copro_testctl.ko
  local f old="" wd=$OUT_DIR/run-all/payload-modlist
  for f in "$u/payload/scenario/run.sh" "$u/payload/abi/run.sh" "$u/payload/cli/run.sh" \
           "$u/BUILDINFO.txt" "$b/payload-scenario/bionic/run-vendor-driver.sh" "$b/root/MANIFEST.txt" "$t"; do
    [ -f "$f" ] || die "p3-payload rebuild: missing ${f#"$STAGEB_DIR"/} (userspace/build.sh, userspace/bionic/build-root.sh, drivers/build.sh stock)"
  done
  mkdir -p "$OUT_DIR/run-all"
  local prev=$OUT_DIR/run-all/payload-prev m
  rm -rf "$prev"
  if [ -f "$A/payload.sha256" ]; then
    old=$OUT_DIR/run-all/payload.sha256.before; cp "$A/payload.sha256" "$old"
    mkdir -p "$prev"   # documentation files + manifests of the previous snapshot
    for m in "${MANIFESTS[@]}"; do [ ! -f "$A/$m" ] || cp -p "$A/$m" "$prev/"; done
    for m in BUILDINFO.userspace.txt MANIFEST.bionic.txt; do [ ! -f "$P/$m" ] || cp -p "$P/$m" "$prev/"; done
  fi
  # default stock module list of run-stock.sh (dry run: builds the initramfs, starts nothing)
  rm -rf "$wd"
  (cd "$STAGEB_DIR" && bash stock/bringup/run-stock.sh --icount --dry-run --log final-payload-modlist --workdir "$wd") > /dev/null
  [ -s "$wd/modules.list" ] || die "p3-payload rebuild: run-stock.sh --dry-run wrote no modules.list"
  rm -rf "$P"; mkdir -p "$P"
  cp -a "$u/payload/scenario" "$u/payload/abi" "$u/payload/cli" "$P/"
  cp -a "$b/payload-scenario" "$P/scenario-vendor"
  cp "$t" "$P/psl_copro_testctl.ko"
  cp "$u/BUILDINFO.txt" "$P/BUILDINFO.userspace.txt"
  cp "$b/root/MANIFEST.txt" "$P/MANIFEST.bionic.txt"
  { cat "$wd/modules.list"; echo "/stageb/out/p3/a/payload/psl_copro_testctl.ko"; } > "$P/modules-a.list"
  rm -rf "$wd"; rm -f "$LOG_DIR/final-payload-modlist.log"
  # the component scripts write fixed log names that are evidence of earlier phases: keep those,
  # store this run's logs as logs/final-payload-<name>.log
  local keep=$OUT_DIR/run-all/payload-logs.keep l
  local logs=(p3-ref-a-build-payload p3-ab-build-abi-common p3-fix-build-payload p3-fix-build-sysext)
  rm -rf "$keep"; mkdir -p "$keep"
  for l in "${logs[@]}"; do [ ! -f "$LOG_DIR/$l.log" ] || cp -p "$LOG_DIR/$l.log" "$keep/"; done
  local rc=0
  { bash "$STAGEB_DIR/qemu/test/p3/build-p3-payload.sh" &&
    bash "$STAGEB_DIR/qemu/test/p3/build-abi-common.sh" &&
    bash "$STAGEB_DIR/qemu/test/p3/build-fix-payload.sh"; } || rc=$?
  for l in "${logs[@]}"; do
    [ ! -f "$LOG_DIR/$l.log" ] || mv -f "$LOG_DIR/$l.log" "$LOG_DIR/final-payload-$l.log"
    [ ! -f "$keep/$l.log" ] || mv -f "$keep/$l.log" "$LOG_DIR/$l.log"
  done
  rm -rf "$keep"
  [ "$rc" = 0 ] || die "p3-payload rebuild: a payload build script failed (rc $rc), see logs/final-payload-*.log"
  check
  if [ -n "$old" ]; then
    if compare "$old" "$A/payload.sha256"; then
      # every booted file is byte-identical: keep the frozen snapshot's identity (manifests and
      # the two documentation files), so run dirs that record the manifest hash stay valid
      for m in "${MANIFESTS[@]}"; do [ ! -f "$prev/$m" ] || cp -p "$prev/$m" "$A/$m"; done
      for m in BUILDINFO.userspace.txt MANIFEST.bionic.txt; do [ ! -f "$prev/$m" ] || cp -p "$prev/$m" "$P/$m"; done
      echo "p3-payload: rebuilt snapshot boots byte-identical files; previous manifests and documentation files kept"
      check
    else
      echo "p3-payload: the rebuilt snapshot DIFFERS in booted files: configurations a, b and c must be re-run"
    fi
  fi
  rm -rf "$prev"
}

case "${1:-check}" in
  check) check ;;
  rebuild) rebuild ;;
  compare) compare "${2:?OLD manifest}" "${3:?NEW manifest}" ;;
  -h|--help) sed -n '3,/^set -euo/{/^set -euo/!p;}' "$0" | sed 's/^# \{0,1\}//' ;;
  *) die "usage: scripts/p3-payload.sh check|rebuild|compare OLD NEW" ;;
esac
