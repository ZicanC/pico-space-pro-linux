#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# b10k-build.sh - build the stage B kernel variant "emu" (6.12.58-stageb-emu), the clean-room
# drivers against it, and the depmod module tree + Image export that the devtools "vivian-qemu"
# backend consumes. Owner: B10-K (docs/b10-emu-kernel.md). It does NOT touch the base / debug
# variants or anything else stage B has frozen.
#
#   scripts/b10k-build.sh restore     restore kernel/ and drivers/ from git (read-only, see below)
#   scripts/b10k-build.sh prepare     out/b10k/{kdir,ddir}: restored scripts + emu patches
#   scripts/b10k-build.sh config      generate and assert the emu .config only (no build)
#   scripts/b10k-build.sh kernel      build the emu kernel        -> out/b10k/kernel/emu/
#   scripts/b10k-build.sh drivers     build the clean-room stack  -> out/b10k/drivers/mainline-emu/
#   scripts/b10k-build.sh modtree     install + depmod the module tree, export the Image
#                                     -> out/export/emu/ (Image, kernelrelease,
#                                        lib/modules/<rel>/, modules*.list, SHA256SUMS)
#   scripts/b10k-build.sh verify      check the installed module tree (depmod resolution, …)
#   scripts/b10k-build.sh all         restore prepare kernel drivers modtree verify
#
# kernel/ and drivers/ are not in the live tree any more: they were archived to the branch
# later/stage-b-c (commit 56c4bbf, path stages/stageB/) of the repo ~/Documents/GitHub/
# pico-space-linux.nosync and deleted locally. "restore" unpacks that commit with
# "git archive | tar" into out/export/src/{kernel,drivers}/ - a READ-ONLY restore of that
# commit, no git state is touched, and clean.sh keeps out/export. "prepare" copies them to
# out/b10k/{kdir,ddir}/ and applies the few textual changes the third variant needs (the
# restored trees themselves are never modified).
#
# Environment: JOBS (default 3), FORCE=1 (rebuild the kernel anyway).
# Backend (M5.8): PSL_BUILD_BACKEND=builder (default) runs the toolchain steps in the Builder VM
# (scripts/builder-job.sh via "psl builder job"; clang/LLVM 23 of Arch Linux ARM, no Docker) and
# the host-only steps (restore/prepare) here; the results come back to out/builder/<variant>/ and are
# installed where the docker path writes them (INSTALL=0 leaves them in out/builder/ for a
# comparison; "install" copies them later). PSL_BUILD_BACKEND=docker: the docker path, unchanged.
#
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/.." && pwd)"
: "${JOBS:=3}"
export OUT_DIR="$S/out/b10k"          # every artefact of this task stays here (or in out/export)
# Inside the Builder VM (builder-job.sh, PSL_IN_BUILDER=1) builder-env.sh replaces env.sh: same
# variables, but drun runs commands directly instead of in the docker image.
if [ "${PSL_IN_BUILDER:-0}" = 1 ]; then export PSL_ENV_SH="$HERE/builder-env.sh"; else export PSL_ENV_SH="$S/env.sh"; fi
# shellcheck source=../env.sh
source "$PSL_ENV_SH"

B10=$S/out/b10k
EXPORT=$S/out/export
SRC=$EXPORT/src                        # read-only restore of 56c4bbf stages/stageB/
KDIR=$B10/kdir                         # patched copy of the restored kernel/
DDIR=$B10/ddir                         # patched copy of the restored drivers/
KDIR_C=/stageb/out/b10k/kdir
OUT_ROOT_C=/stageb/out/b10k
VARIANT=emu
REPO=${PSL_ARCHIVE_REPO:-$HOME/Documents/GitHub/pico-space-linux.nosync}
COMMIT=${PSL_ARCHIVE_COMMIT:-56c4bbf}
LOGP=$LOG_DIR/b10-k

mkdir -p "$B10" "$EXPORT"

# subst FILE OLD NEW: literal replacement, exactly one occurrence required.
subst() {
  python3 - "$1" "$2" "$3" <<'PY'
import sys
path, old, new = sys.argv[1], sys.argv[2], sys.argv[3]
t = open(path).read()
n = t.count(old)
if n != 1:
    sys.exit("subst: %d occurrences (want 1) of %r in %s" % (n, old[:60], path))
open(path, "w").write(t.replace(old, new))
PY
}

cmd_restore() {
  [ -d "$REPO/.git" ] || die "archive repo not found: $REPO"
  mkdir -p "$SRC"
  rm -rf "$SRC/kernel" "$SRC/drivers"
  local full
  full=$(git -C "$REPO" rev-parse "$COMMIT^{commit}") || die "cannot resolve $COMMIT"
  git -C "$REPO" archive "$COMMIT" stages/stageB/kernel stages/stageB/drivers |
    tar -x -C "$SRC" --strip-components=2 || die "git archive failed"
  cat > "$SRC/README-restore.txt" <<EOF
Read-only restore of the repo $(basename "$REPO"), commit $COMMIT, path stages/stageB/
(branch later/stage-b-c): kernel/ and drivers/ as they were before the 2026-12-11 slim-down.
Unpacked with "git archive | tar"; no git state was touched and nothing here is edited.
scripts/b10k-build.sh prepare copies these trees to out/b10k/{kdir,ddir} and patches the copies.
EOF
  # machine-readable: what the exported module trees were actually built from, for the
  # driver_commit= line of out/export/*/EXPORT-INFO.txt (devtools reads that line).
  printf '%s\n' "$full" > "$SRC/SRC-COMMIT.txt"
  log "restore: $SRC/{kernel,drivers} from $COMMIT ($(du -sk "$SRC" | cut -f1) KB)"
}

cmd_prepare() {
  [ -d "$SRC/kernel" ] && [ -d "$SRC/drivers" ] || die "nothing restored yet: run 'restore' first"
  rm -rf "$KDIR" "$DDIR"
  mkdir -p "$KDIR" "$DDIR"
  cp -a "$SRC/kernel/." "$KDIR/"
  cp -a "$SRC/drivers/." "$DDIR/"
  cp "$HERE/b10k-emu.fragment" "$KDIR/emu.fragment"
  cp "$HERE/b10k-modules.keep.emu" "$KDIR/modules.keep.emu"

  local f=$KDIR/in-container-build.sh
  subst "$f" 'case "$VARIANT" in base|debug) ;; *) die "unknown variant '"'"'$VARIANT'"'"'";; esac' \
             'case "$VARIANT" in base|debug|emu) ;; *) die "unknown variant '"'"'$VARIANT'"'"'";; esac'
  subst "$f" 'KDIR=/stageb/kernel'          'KDIR=${KDIR:-/stageb/kernel}'
  subst "$f" 'OUT=/stageb/out/kernel/$VARIANT' 'OUT=${OUT_ROOT:-/stageb/out}/kernel/$VARIANT'
  subst "$f" '  [ "$VARIANT" != debug ] || echo "$KDIR/debug.fragment"' \
             '  [ "$VARIANT" != debug ] || echo "$KDIR/debug.fragment"
  [ "$VARIANT" != emu ] || echo "$KDIR/emu.fragment"'
  # prune_modules: the emu variant keeps zram/zsmalloc/lz4 as modules on top of modules.keep
  subst "$f" 'keep=$(grep -Ev '"'"'^[[:space:]]*(#|$)'"'"' "$KDIR/modules.keep" | paste -sd'"'"'|'"'"')' \
             'keep=$(cat "$KDIR/modules.keep" $([ "$VARIANT" != emu ] || echo "$KDIR/modules.keep.emu") | grep -Ev '"'"'^[[:space:]]*(#|$)'"'"' | paste -sd'"'"'|'"'"')'
  # both check_config call sites: emu.fragment goes LAST, so it overrides stageb.fragment
  # and config.expect (LOCALVERSION, DEVTMPFS, VIRTIO_PCI_LIB, the trimmed subsystems …)
  python3 - "$f" <<'PY'
import sys
p = sys.argv[1]
t = open(p).read()
old = '$([ "$VARIANT" != debug ] || echo "$KDIR/debug.fragment") "$KDIR/config.expect"'
new = old + ' $([ "$VARIANT" != emu ] || echo "$KDIR/emu.fragment")'
if t.count(old) != 2:
    sys.exit("check_config call sites: %d (want 2)" % t.count(old))
open(p, "w").write(t.replace(old, new))
PY
  # the restored scripts are no longer next to env.sh
  subst "$f" 'STAGEA_FRAGMENT=${STAGEA_FRAGMENT:-}' 'STAGEA_FRAGMENT=${STAGEA_FRAGMENT:-}'

  # export modules.builtin / .modinfo / modules.order as well: devtools' module_closure()
  # reads modules.builtin to tolerate a module that is built in, and depmod warns without them
  subst "$f" '  cp "$KO/Module.symvers" "$OUT/Module.symvers"' \
             '  cp "$KO/Module.symvers" "$OUT/Module.symvers"
  for x in modules.builtin modules.builtin.modinfo modules.order; do cp "$KO/$x" "$OUT/$x"; done'

  f=$KDIR/build-ext-module.sh
  # the LLVM version suffix comes from the environment, as in in-container-build.sh (default -19,
  # the docker image's clang-19); the Builder VM passes LLVM_SUFFIX=-23 (M5.8, builder-job.sh)
  subst "$f" 'ARCH=arm64 LLVM=-19 M="$B"' 'ARCH=arm64 LLVM="${LLVM_SUFFIX:--19}" M="$B"'
  python3 - "$f" <<'PY'
import sys
p = sys.argv[1]
t = open(p).read()
if t.count("llvm-nm-19 ") != 2:
    sys.exit("llvm-nm-19: %d occurrences (want 2)" % t.count("llvm-nm-19 "))
open(p, "w").write(t.replace("llvm-nm-19 ", '"llvm-nm${LLVM_SUFFIX:--19}" '))
PY
  subst "$f" 'info=/stageb/out/kernel/$VARIANT/build-info.txt' \
             'info=${OUT_ROOT:-/stageb/out}/kernel/$VARIANT/build-info.txt'
  subst "$f" 'case "${1:-}" in base|debug) VARIANT=$1; shift ;; esac' \
             'case "${1:-}" in base|debug|emu) VARIANT=$1; shift ;; esac'
  subst "$f" 'source "$HERE/../env.sh"' 'source "${PSL_ENV_SH:-$HERE/../env.sh}"'
  subst "$f" '     -e KMI_STRICT="${KMI_STRICT:-0}" -- \
  /stageb/kernel/build-ext-module.sh --in-container' \
             '     -e KMI_STRICT="${KMI_STRICT:-0}" -e OUT_ROOT="${OUT_ROOT_C:-/stageb/out}" -- \
  "${KDIR_C:-/stageb/kernel}/build-ext-module.sh" --in-container'

  f=$DDIR/build.sh
  subst "$f" 'source "$HERE/../env.sh"' 'source "${PSL_ENV_SH:-$HERE/../env.sh}"'
  subst "$f" '"$STAGEB_DIR/kernel/build-ext-module.sh"' '"${PSL_KERNEL_DIR:-$STAGEB_DIR/kernel}/build-ext-module.sh"'
  subst "$f" 'if [ "$TARGET" = stock ] && [ "${DEBUG:-0}" = 1 ]; then die "DEBUG=1 only exists for the mainline target"; fi' \
             'if [ "$TARGET" = mainline ] && [ "${EMU:-0}" = 1 ]; then VARIANT=emu; OUTNAME=mainline-emu; fi
if [ "$TARGET" = stock ] && [ "${DEBUG:-0}" = 1 ]; then die "DEBUG=1 only exists for the mainline target"; fi'
  log "prepare: $KDIR + $DDIR patched for the emu variant"
}

# run the in-container kernel build; MODE = all | config
kbuild() {
  local mode=$1
  local name=psl-stageb-emuk-kbuild
  local runlog=$LOGP-kernel-$mode.log
  ensure_base_image
  docker volume inspect psl-stageb-kbuild >/dev/null 2>&1 || docker volume create psl-stageb-kbuild >/dev/null
  if docker ps --format '{{.Names}}' | grep -x "$name" >/dev/null; then die "container $name already running"; fi
  docker rm "$name" >/dev/null 2>&1 || true
  mkdir -p "$OUT_DIR/kernel/$VARIANT"
  log "emu kernel: mode=$mode jobs=$JOBS -> $runlog"
  drun --name "$name" --cpus "$JOBS" -v psl-stageb-kbuild:/kbuild \
       -e KERNEL_JOBS="$JOBS" -e FORCE="${FORCE:-0}" -e KEEP_OBJECTS=0 \
       -e KDIR="$KDIR_C" -e OUT_ROOT="$OUT_ROOT_C" \
       -- "$KDIR_C/in-container-build.sh" "$VARIANT" "$mode" 2>&1 | tee "$runlog" |
    grep --line-buffered -E '^\[[0-9:]+\] |error:|Error |warning:'
  local rc=${PIPESTATUS[0]}
  [ "$rc" -eq 0 ] || die "emu kernel build failed (exit $rc), see $runlog"
  log "emu kernel: OK ($(tail -n1 "$runlog" | sed 's/^\[[0-9:]*\] //'))"
}

cmd_config()  { kbuild config; }
cmd_kernel()  { kbuild all; }

cmd_drivers() {
  [ -f "$OUT_DIR/kernel/$VARIANT/config" ] || die "build the emu kernel first"
  log "drivers (emu): $DDIR/build.sh mainline, TSYNC=1 HDMA=1 -> $LOGP-drivers.log"
  EMU=1 TSYNC=1 HDMA=1 \
  PSL_KERNEL_DIR="$KDIR" KDIR_C="$KDIR_C" OUT_ROOT_C="$OUT_ROOT_C" \
  DRV_LOG="$LOGP-drivers.log" bash "$DDIR/build.sh" mainline || die "driver build failed"
}

# ------------------------------------------------------------------ module tree + Image export
# Export layout agreed with the devtools session (out/export/emu/):
#   kernelrelease            the version string, one line
#   Image                    the emu kernel
#   config-<rel>             the .config it was built from (provenance)
#   lib/modules/<rel>/       depmod'd, uncompressed; kernel/ = in-tree modules
#                            (virtio_blk, zram, zsmalloc, ...), extra/ = the psl_* clean-room set
#   modules.list             load order of the co-processor stack (module names)
#   modules-b8.list          + the B8 sensor / time-sync modules
#   modules-hdma.list        + the B6 HDMA modules
#   SHA256SUMS               over everything above (devtools' "kernel" field looks up "Image")
cmd_modtree() {
  local rel kdir mods n root
  rel=$(cat "$OUT_DIR/kernel/$VARIANT/kernelrelease") || die "no kernelrelease"
  root=$EXPORT/emu
  kdir=$root/lib/modules/$rel
  mods=$OUT_DIR/drivers/mainline-emu
  [ -d "$mods" ] || die "no clean-room modules for the emu variant ($mods)"
  rm -rf "${root:?}/lib"
  mkdir -p "$kdir/kernel" "$kdir/extra"

  local k
  for k in "$OUT_DIR/kernel/$VARIANT/modules"/*.ko; do install -m 644 "$k" "$kdir/kernel/"; done
  for k in "$mods"/*/*.ko; do install -m 644 "$k" "$kdir/extra/"; done
  install -m 644 "$OUT_DIR/kernel/$VARIANT/System.map" "$kdir/System.map"
  for k in modules.builtin modules.builtin.modinfo modules.order; do
    [ -f "$OUT_DIR/kernel/$VARIANT/$k" ] && install -m 644 "$OUT_DIR/kernel/$VARIANT/$k" "$kdir/$k"
  done

  # depmod runs in the tools image (macOS has no depmod); -b <root> expects <root>/lib/modules/<rel>
  drun -- depmod -b /stageb/out/export/emu -F "/stageb/out/export/emu/lib/modules/$rel/System.map" "$rel" ||
    die "depmod failed"

  echo "$rel" > "$root/kernelrelease"
  install -m 644 "$OUT_DIR/kernel/$VARIANT/Image" "$root/Image"
  install -m 644 "$OUT_DIR/kernel/$VARIANT/config" "$root/config-$rel"

  # load lists: the names, in the order drivers/build.sh published (container paths -> basenames)
  local src dst
  for src in modules modules-b8 modules-hdma; do
    [ -f "$OUT_DIR/drivers/mainline/$VARIANT/$src.list" ] || continue
    dst=$root/$src.list
    { echo "# load order of the Vivian co-processor stack for $rel (b10-k; docs/b10-emu-kernel.md)."
      echo "# One module name per line, dependencies first; resolve with"
      echo "#   modprobe -d <this dir> -S $rel <name>    (or insmod lib/modules/$rel/{kernel,extra}/<name>.ko)"
      echo "# Generated from out/b10k/drivers/mainline/$VARIANT/$src.list - do not hand-edit."
      grep -v '^#' "$OUT_DIR/drivers/mainline/$VARIANT/$src.list" | sed 's|.*/||; s|\.ko$||'
    } > "$dst"
  done

  { echo "kernelrelease=$rel"
    echo "variant=$VARIANT"
    echo "driver_commit=$(cat "$SRC/SRC-COMMIT.txt" 2>/dev/null || echo unknown)"
    echo "built_utc=$(sed -n 's/^build_started_utc=//p' "$OUT_DIR/kernel/$VARIANT/build-info.txt")"
    echo "image_sha256=$(sed -n 's/^image_sha256=//p' "$OUT_DIR/kernel/$VARIANT/build-info.txt")"
    echo "modules_kernel=$(ls "$kdir/kernel" | wc -l | tr -d ' ')"
    echo "modules_extra=$(ls "$kdir/extra" | wc -l | tr -d ' ')"
    echo "exported_utc=$(date -u +%FT%TZ)"
  } > "$root/EXPORT-INFO.txt"

  (cd "$root" && find . -type f ! -name SHA256SUMS | sort | sed 's|^\./||' | xargs shasum -a 256 > SHA256SUMS)
  n=$(find "$kdir" -name '*.ko' | wc -l | tr -d ' ')
  log "modtree: $root ($n modules, $(du -sk "$root" | cut -f1) KB); SHA256SUMS $(wc -l < "$root/SHA256SUMS" | tr -d ' ') lines"
}

cmd_verify() {
  local rel kdir root rc=0
  rel=$(cat "$OUT_DIR/kernel/$VARIANT/kernelrelease")
  root=$EXPORT/emu
  kdir=$root/lib/modules/$rel
  {
    echo "# b10-k module tree verification $(date -u +%FT%TZ)"
    echo "# tree: out/export/emu/lib/modules/$rel"
    echo
    echo "== files"
    (cd "$root" && find . -type f | sort | sed 's|^\./||')
    echo
    echo "== compressed modules (must be none)"
    find "$kdir" \( -name '*.ko.gz' -o -name '*.ko.xz' -o -name '*.ko.zst' \) | sed "s|$root/||"
    echo "(none above = OK)"
    echo
    echo "== duplicate basenames (must be none: psl's pseudo vendor_boot /lib/modules is flat)"
    find "$kdir" -name '*.ko' -exec basename {} \; | sort | uniq -d
    echo "(none above = OK)"
    echo
    echo "== modprobe --show-depends (depmod resolution, dry run)"
    for m in virtio_blk zram zsmalloc virtio_pci virtio_gpu virtio_net 9pnet_virtio \
             $(cd "$kdir/extra" && ls *.ko | sed 's/\.ko$//'); do
      printf '%-24s ' "$m"
      drun -- modprobe -d /stageb/out/export/emu -S "$rel" --show-depends --ignore-install "$m" 2>&1 |
        sed "s|insmod /stageb/out/export/emu/lib/modules/$rel/|insmod |" | tr '\n' ' '
      echo
    done
    echo
    echo "== index sizes"
    wc -l "$kdir"/modules.dep "$kdir"/modules.alias "$kdir"/modules.builtin 2>/dev/null | sed "s|$kdir/||"
    echo
    echo "== vermagic of every module (must be '$rel SMP preempt mod_unload modversions aarch64')"
    drun -- sh -c 'for k in $(find /stageb/out/export/emu/lib/modules -name "*.ko" | sort); do
        printf "%-28s %s\n" "$(basename "$k")" "$(modinfo -F vermagic "$k")"; done'
    echo
    echo "== load lists"
    for l in "$root"/modules*.list; do echo "--- $(basename "$l")"; grep -v '^#' "$l"; done
    echo
    echo "== export"
    ls -l "$root"
    cat "$root/EXPORT-INFO.txt"
    echo "--- SHA256SUMS"
    cat "$root/SHA256SUMS"
  } > "$LOGP-verify.log" 2>&1 || rc=$?
  grep -E '^(==|\(none)' "$LOGP-verify.log" >&2
  log "verify: $LOGP-verify.log (rc=$rc)"
  return "$rc"
}

cmd_all() { cmd_restore; cmd_prepare; cmd_kernel; cmd_drivers; cmd_modtree; cmd_verify; }

# Builder VM backend: host-only steps here, the rest in the VM (see the header)
if [ "${PSL_IN_BUILDER:-0}" != 1 ] && [ "${PSL_BUILD_BACKEND:-builder}" = builder ]; then
  source "$HERE/builder-host.sh"
  case "${1:-}" in
    restore|prepare) "cmd_$1"; exit $? ;;
    config|kernel|drivers|modtree|verify) builder_job b10k "$1"; exit $? ;;
    all) cmd_restore; cmd_prepare; builder_job b10k kernel drivers modtree verify; exit $? ;;
    install) builder_install b10k; exit $? ;;
  esac
fi

case "${1:-}" in
  restore|prepare|config|kernel|drivers|modtree|verify|all) "cmd_$1" ;;
  *) sed -n '3,/^set -uo/{/^set -uo/!p;}' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
