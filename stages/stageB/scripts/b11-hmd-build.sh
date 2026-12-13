#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# b11-hmd-build.sh - build and export the kernel variant "emu-hmd" (6.12.58-stageb-emu-hmd):
# the emu variant of docs/b10-emu-kernel.md plus the compositor session's head-mounted-output
# test patch for virtio-gpu, so that a DRM lease / non-desktop output exists in the emulator.
# Owner: B11 item 4 (docs/b11-frame-interface.md section 7).
#
#   scripts/b11-hmd-build.sh prepare   out/b11/{kdir,ddir}: the b10k trees + the emu-hmd bits
#   scripts/b11-hmd-build.sh src       patched source tree in the kbuild volume (hard-link copy)
#   scripts/b11-hmd-build.sh kernel    build it                 -> out/b11/kernel/emu-hmd/
#   scripts/b11-hmd-build.sh drivers   clean-room stack         -> out/b11/drivers/mainline-emu-hmd/
#   scripts/b11-hmd-build.sh modtree   module tree + Image      -> out/export/emu-hmd/
#   scripts/b11-hmd-build.sh verify    check the installed tree
#   scripts/b11-hmd-build.sh all       prepare src kernel drivers modtree verify
#
# out/export/emu is NOT touched: emu-hmd gets its own LOCALVERSION ("-stageb-emu-hmd"), its own
# module tree and its own export directory, so the devtools backend and every frozen result
# keep using exactly the emu files they use today.
#
# Inputs, all read-only:
#   out/export/src/{kernel,drivers}   the read-only restore of later/stage-b-c (b10k restore)
#   out/b11/kdir/patches/             a copy of ../../compositor/kernel/patches/ - the
#                                     compositor session owns those files, this task only
#                                     copies them
# The patch is applied to a hard-link copy of the kernel source inside the docker volume, not
# to the shared tree, so the frozen base / debug / emu builds cannot be affected by it.
#
# Environment: JOBS (default 3), FORCE=1, PSL_COMPOSITOR_DIR (default ../../compositor).
# Backend (M5.8): PSL_BUILD_BACKEND=builder (default) runs the toolchain steps in the Builder VM
# (scripts/builder-job.sh via "psl builder job"; clang/LLVM 23 of Arch Linux ARM, no Docker) and
# the host-only steps (prepare) here; the results come back to out/builder/<variant>/ and are
# installed where the docker path writes them (INSTALL=0 leaves them in out/builder/ for a
# comparison; "install" copies them later). PSL_BUILD_BACKEND=docker: the docker path, unchanged.
#
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/.." && pwd)"
: "${JOBS:=3}"
export OUT_DIR="$S/out/b11"
# Inside the Builder VM (builder-job.sh, PSL_IN_BUILDER=1) builder-env.sh replaces env.sh: same
# variables, but drun runs commands directly instead of in the docker image.
if [ "${PSL_IN_BUILDER:-0}" = 1 ]; then export PSL_ENV_SH="$HERE/builder-env.sh"; else export PSL_ENV_SH="$S/env.sh"; fi
# shellcheck source=../env.sh
source "$PSL_ENV_SH"

B10=$S/out/b10k
B11=$S/out/b11
EXPORT=$S/out/export
SRCDIR=$EXPORT/src
KDIR=$B11/kdir
DDIR=$B11/ddir
KDIR_C=/stageb/out/b11/kdir
OUT_ROOT_C=/stageb/out/b11
VARIANT=emu-hmd
REL_EXPECT=6.12.58-stageb-emu-hmd
KVER=${KERNEL_VERSION:-6.12.58}
COMP=${PSL_COMPOSITOR_DIR:-$(cd "$S/../compositor" 2>/dev/null && pwd)}
LOGP=$LOG_DIR/b11-hmd
mkdir -p "$B11"

subst() {
  python3 - "$1" "$2" "$3" <<'PY'
import sys
path, old, new = sys.argv[1], sys.argv[2], sys.argv[3]
t = open(path).read()
n = t.count(old)
if n != 1:
    sys.exit("subst: %d occurrences (want 1) of %r in %s" % (n, old[:70], path))
open(path, "w").write(t.replace(old, new))
PY
}

cmd_prepare() {
  [ -d "$B10/kdir" ] && [ -d "$B10/ddir" ] ||
    die "run scripts/b10k-build.sh restore prepare first (need $B10/{kdir,ddir})"
  [ -n "$COMP" ] && [ -d "$COMP/kernel/patches" ] ||
    die "compositor kernel patches not found (PSL_COMPOSITOR_DIR=$COMP)"
  rm -rf "$KDIR" "$DDIR"
  mkdir -p "$KDIR" "$DDIR" "$KDIR/patches"
  cp -a "$B10/kdir/." "$KDIR/"
  cp -a "$B10/ddir/." "$DDIR/"
  # read-only copy of the compositor session's patches; that session owns the originals
  cp "$COMP"/kernel/patches/*.patch "$KDIR/patches/"
  # The patch set is SOURCE, and the in-container staleness stamp (input_stamp, from the
  # b10k kernel scripts) only hashes the .config, the upstream tarball, the compilers and
  # the version strings - not the content of the patched tree. Without this file a changed
  # patch left the previous Image in place and reported "up to date". The patched tree
  # itself gets its own stamp in cmd_src; this one makes the KERNEL step notice too.
  cat "$KDIR/patches"/*.patch | shasum -a 256 | cut -d" " -f1 > "$KDIR/patchset.sha"
  cat > "$KDIR/patches/SOURCE.txt" <<EOF
Copied read-only from $COMP/kernel/patches on $(date -u +%FT%TZ).
Owner: the compositor session. Do not edit here; change the originals instead.
$(cd "$COMP/kernel/patches" && shasum -a 256 ./*.patch)
EOF
  # the only configuration difference to emu: its own version string
  cat > "$KDIR/hmd.fragment" <<'EOF'
# emu-hmd = the emu variant (scripts/b10k-emu.fragment) + the compositor session's
# head-mounted-output test patch for virtio-gpu. The patch is source, not configuration,
# so the only option this fragment adds is a version string of its own: the module tree,
# the vermagic and out/export/emu-hmd/ must never be mistaken for the emu ones.
CONFIG_LOCALVERSION="-stageb-emu-hmd"
EOF

  local f=$KDIR/in-container-build.sh
  subst "$f" 'case "$VARIANT" in base|debug|emu) ;;' \
             'case "$VARIANT" in base|debug|emu|emu-hmd) ;;'
  subst "$f" 'SRC=$W/linux-$V' 'SRC=${KSRC:-$W/linux-$V}'
  # emu-hmd builds a patched tree, so the patch set belongs in the staleness stamp
  subst "$f" '    echo "$KBUILD_BUILD_TIMESTAMP|$KBUILD_BUILD_USER|$KBUILD_BUILD_HOST|$V|$VARIANT"' \
             '    echo "$KBUILD_BUILD_TIMESTAMP|$KBUILD_BUILD_USER|$KBUILD_BUILD_HOST|$V|$VARIANT"
    [ "$VARIANT" != emu-hmd ] || cat "$KDIR/patchset.sha"'
  subst "$f" '  [ "$VARIANT" != emu ] || echo "$KDIR/emu.fragment"' \
             '  case "$VARIANT" in emu|emu-hmd) echo "$KDIR/emu.fragment" ;; esac
  [ "$VARIANT" != emu-hmd ] || echo "$KDIR/hmd.fragment"'
  subst "$f" '$([ "$VARIANT" != emu ] || echo "$KDIR/modules.keep.emu")' \
             '$(case "$VARIANT" in emu|emu-hmd) echo "$KDIR/modules.keep.emu" ;; esac)'
  python3 - "$f" <<'PY'
import sys
p = sys.argv[1]
t = open(p).read()
old = '"$KDIR/config.expect" $([ "$VARIANT" != emu ] || echo "$KDIR/emu.fragment")'
new = ('"$KDIR/config.expect" '
       '$(case "$VARIANT" in emu|emu-hmd) echo "$KDIR/emu.fragment" ;; esac) '
       '$([ "$VARIANT" != emu-hmd ] || echo "$KDIR/hmd.fragment")')
if t.count(old) != 2:
    sys.exit("check_config call sites: %d (want 2)" % t.count(old))
open(p, "w").write(t.replace(old, new))
PY

  f=$KDIR/build-ext-module.sh
  subst "$f" 'case "${1:-}" in base|debug|emu) VARIANT=$1; shift ;; esac' \
             'case "${1:-}" in base|debug|emu|emu-hmd) VARIANT=$1; shift ;; esac'

  f=$DDIR/build.sh
  subst "$f" 'if [ "$TARGET" = mainline ] && [ "${EMU:-0}" = 1 ]; then VARIANT=emu; OUTNAME=mainline-emu; fi' \
             'if [ "$TARGET" = mainline ] && [ "${EMU:-0}" = 1 ]; then VARIANT=emu; OUTNAME=mainline-emu; fi
if [ "$TARGET" = mainline ] && [ "${HMD:-0}" = 1 ]; then VARIANT=emu-hmd; OUTNAME=mainline-emu-hmd; fi'
  log "prepare: $KDIR + $DDIR ready for variant $VARIANT ($(ls "$KDIR/patches"/*.patch | wc -l | tr -d ' ') patch files)"
}

# A hard-link copy of the pristine source with the patch applied, inside the kbuild volume.
cmd_src() {
  local name=psl-stageb-hmd-src sha
  [ -d "$KDIR/patches" ] || die "run 'prepare' first"
  [ -f "$KDIR/patchset.sha" ] || die "run 'prepare' first (no $KDIR/patchset.sha)"
  sha=$(cut -c1-16 "$KDIR/patchset.sha")
  ensure_base_image
  docker volume inspect psl-stageb-kbuild >/dev/null 2>&1 ||
    die "docker volume psl-stageb-kbuild missing: build the emu kernel first (b10k-build.sh kernel)"
  docker rm "$name" >/dev/null 2>&1 || true
  log "src: patched source tree linux-$KVER-hmd (patch set $sha) -> $LOGP-src.log"
  drun --name "$name" -v psl-stageb-kbuild:/kbuild -- \
    sh -euc '
      V=$1; SHA=$2
      SRC=/kbuild/linux-$V; DST=/kbuild/linux-$V-hmd
      [ -d "$SRC" ] || { echo "no pristine tree $SRC (build the emu kernel first)"; exit 1; }
      if [ -f "$DST/.psl-hmd-stamp" ] && [ "$(cat "$DST/.psl-hmd-stamp")" = "$SHA" ]; then
        echo "patched tree is current ($SHA)"; exit 0
      fi
      rm -rf "$DST"
      cp -al "$SRC" "$DST"
      cd "$DST"
      # break the hard links of every file the patches touch, so the pristine tree
      # (shared by the base / debug / emu builds) keeps its contents
      for p in /stageb/out/b11/kdir/patches/*.patch; do
        sed -n "s|^--- a/||p" "$p"
      done | sort -u | while read -r f; do
        [ -f "$f" ] || { echo "patch target missing: $f"; exit 1; }
        cp "$SRC/$f" "$f.psl-tmp" && mv -f "$f.psl-tmp" "$f"
        echo "unlinked $f"
      done
      for p in /stageb/out/b11/kdir/patches/*.patch; do
        echo "applying $(basename "$p")"
        patch -p1 --no-backup-if-mismatch --fuzz=0 < "$p"
      done
      grep -q psl_hmd drivers/gpu/drm/virtio/virtgpu_display.c || { echo "patch did not apply"; exit 1; }
      [ "$(stat -c %h drivers/gpu/drm/virtio/virtgpu_display.c)" = 1 ] ||
        { echo "patched file is still hard-linked to the pristine tree"; exit 1; }
      if grep -q psl_hmd "$SRC/drivers/gpu/drm/virtio/virtgpu_display.c"; then
        echo "the pristine tree was modified - refusing"; exit 1
      fi
      echo "$SHA" > .psl-hmd-stamp
      echo "patched tree ready: $DST"
    ' sh "$KVER" "$sha" 2>&1 | tee "$LOGP-src.log"
  [ "${PIPESTATUS[0]}" -eq 0 ] || die "patched source tree failed, see $LOGP-src.log"
}

kbuild() {
  local mode=$1 rc
  local name=psl-stageb-hmdk-kbuild runlog=$LOGP-kernel-$mode.log
  ensure_base_image
  if docker ps --format '{{.Names}}' | grep -x "$name" >/dev/null; then die "container $name already running"; fi
  docker rm "$name" >/dev/null 2>&1 || true
  mkdir -p "$OUT_DIR/kernel/$VARIANT"
  log "$VARIANT kernel: mode=$mode jobs=$JOBS -> $runlog"
  drun --name "$name" --cpus "$JOBS" -v psl-stageb-kbuild:/kbuild \
       -e KERNEL_JOBS="$JOBS" -e FORCE="${FORCE:-0}" -e KEEP_OBJECTS=0 \
       -e KDIR="$KDIR_C" -e OUT_ROOT="$OUT_ROOT_C" -e KSRC="/kbuild/linux-$KVER-hmd" \
       -- "$KDIR_C/in-container-build.sh" "$VARIANT" "$mode" 2>&1 | tee "$runlog" |
    grep --line-buffered -E '^\[[0-9:]+\] |error:|Error |warning:'
  rc=${PIPESTATUS[0]}
  [ "$rc" -eq 0 ] || die "$VARIANT kernel build failed (exit $rc), see $runlog"
  log "$VARIANT kernel: OK ($(tail -n1 "$runlog" | sed 's/^\[[0-9:]*\] //'))"
}

cmd_config() { kbuild config; }
cmd_kernel() { kbuild all; }

cmd_drivers() {
  [ -f "$OUT_DIR/kernel/$VARIANT/config" ] || die "build the $VARIANT kernel first"
  log "drivers ($VARIANT): TSYNC=1 HDMA=1 -> $LOGP-drivers.log"
  HMD=1 TSYNC=1 HDMA=1 \
  PSL_KERNEL_DIR="$KDIR" KDIR_C="$KDIR_C" OUT_ROOT_C="$OUT_ROOT_C" \
  DRV_LOG="$LOGP-drivers.log" bash "$DDIR/build.sh" mainline || die "driver build failed"
}

# Same export layout as out/export/emu (docs/b9-devtools-backend.md section 7 item 3).
cmd_modtree() {
  local rel kdir mods root k src dst n
  rel=$(cat "$OUT_DIR/kernel/$VARIANT/kernelrelease") || die "no kernelrelease"
  [ "$rel" = "$REL_EXPECT" ] || die "unexpected kernelrelease '$rel' (want $REL_EXPECT)"
  root=$EXPORT/$VARIANT
  kdir=$root/lib/modules/$rel
  mods=$OUT_DIR/drivers/mainline-$VARIANT
  [ -d "$mods" ] || die "no clean-room modules for $VARIANT ($mods)"
  rm -rf "${root:?}/lib"
  mkdir -p "$kdir/kernel" "$kdir/extra"
  for k in "$OUT_DIR/kernel/$VARIANT/modules"/*.ko; do install -m 644 "$k" "$kdir/kernel/"; done
  for k in "$mods"/*/*.ko; do install -m 644 "$k" "$kdir/extra/"; done
  install -m 644 "$OUT_DIR/kernel/$VARIANT/System.map" "$kdir/System.map"
  for k in modules.builtin modules.builtin.modinfo modules.order; do
    [ -f "$OUT_DIR/kernel/$VARIANT/$k" ] && install -m 644 "$OUT_DIR/kernel/$VARIANT/$k" "$kdir/$k"
  done
  drun -- depmod -b "/stageb/out/export/$VARIANT" \
       -F "/stageb/out/export/$VARIANT/lib/modules/$rel/System.map" "$rel" || die "depmod failed"

  echo "$rel" > "$root/kernelrelease"
  install -m 644 "$OUT_DIR/kernel/$VARIANT/Image" "$root/Image"
  install -m 644 "$OUT_DIR/kernel/$VARIANT/config" "$root/config-$rel"
  for src in modules modules-b8 modules-hdma; do
    [ -f "$OUT_DIR/drivers/mainline/$VARIANT/$src.list" ] || continue
    dst=$root/$src.list
    { echo "# load order of the Vivian co-processor stack for $rel (b11 emu-hmd)."
      echo "# One module name per line, dependencies first; resolve with"
      echo "#   modprobe -d <this dir> -S $rel <name>"
      echo "# Generated from out/b11/drivers/mainline/$VARIANT/$src.list - do not hand-edit."
      grep -v '^#' "$OUT_DIR/drivers/mainline/$VARIANT/$src.list" | sed 's|.*/||; s|\.ko$||'
    } > "$dst"
  done
  # A build identity the user of this tree can quote (B18g asked for it: the
  # export is rebuilt in place, so "which export did I run against" had no
  # answer). export_id is over every file of the tree EXCEPT EXPORT-INFO.txt
  # and SHA256SUMS, so it does not depend on itself and cmd_verify can
  # re-derive it.
  local export_id
  export_id=$(cd "$root" && find . -type f ! -name SHA256SUMS \
                ! -name EXPORT-INFO.txt | LC_ALL=C sort \
              | xargs shasum -a 256 | shasum -a 256 | cut -c1-64)
  { echo "kernelrelease=$rel"
    echo "variant=$VARIANT"
    echo "export_id=$export_id"
    echo "model_build_id=$(sed -n 's/^build_id=//p' \
                           "$STAGEB_DIR/qemu/MODEL_VERSION" 2>/dev/null \
                           || echo unknown)"
    echo "driver_commit=$(cat "$SRCDIR/SRC-COMMIT.txt" 2>/dev/null || echo unknown)"
    echo "base_variant=emu (scripts/b10k-emu.fragment) + scripts/b11-hmd-build.sh hmd.fragment"
    echo "source_patches=$(cd "$KDIR/patches" && ls ./*.patch | tr '\n' ' ')"
    echo "source_patch_sha256=$(cat "$KDIR/patches"/*.patch | shasum -a 256 | cut -d' ' -f1)"
    echo "built_utc=$(sed -n 's/^build_started_utc=//p' "$OUT_DIR/kernel/$VARIANT/build-info.txt")"
    echo "image_sha256=$(sed -n 's/^image_sha256=//p' "$OUT_DIR/kernel/$VARIANT/build-info.txt")"
    echo "modules_kernel=$(ls "$kdir/kernel" | wc -l | tr -d ' ')"
    echo "modules_extra=$(ls "$kdir/extra" | wc -l | tr -d ' ')"
    echo "module_param=virtio_gpu.psl_hmd=<output> virtio_gpu.psl_non_desktop=0|1"
    echo "exported_utc=$(date -u +%FT%TZ)"
  } > "$root/EXPORT-INFO.txt"
  (cd "$root" && find . -type f ! -name SHA256SUMS | sort | sed 's|^\./||' | xargs shasum -a 256 > SHA256SUMS)
  n=$(find "$kdir" -name '*.ko' | wc -l | tr -d ' ')
  log "modtree: $root ($n modules, $(du -sk "$root" | cut -f1) KB)"
}

cmd_verify() {
  local rel root kdir rc=0
  rel=$(cat "$OUT_DIR/kernel/$VARIANT/kernelrelease")
  root=$EXPORT/$VARIANT
  kdir=$root/lib/modules/$rel
  {
    echo "# b11 emu-hmd module tree verification $(date -u +%FT%TZ)"
    echo "== files"; (cd "$root" && find . -type f | sort | sed 's|^\./||')
    echo; echo "== compressed modules (must be none)"
    find "$kdir" \( -name '*.ko.gz' -o -name '*.ko.xz' -o -name '*.ko.zst' \) | sed "s|$root/||"
    echo "(none above = OK)"
    echo; echo "== duplicate basenames (must be none)"
    find "$kdir" -name '*.ko' -exec basename {} \; | sort | uniq -d
    echo "(none above = OK)"
    echo; echo "== the emu export must be untouched by this task"
    (cd "$EXPORT/emu" && shasum -a 256 -c SHA256SUMS 2>&1 | grep -cv ': OK$' | sed 's/^/non-OK lines: /')
    echo; echo "== vermagic (must be '$rel ...')"
    drun -- sh -c 'for k in $(find /stageb/out/export/emu-hmd/lib/modules -name "*.ko" | sort); do
        printf "%-28s %s\n" "$(basename "$k")" "$(modinfo -F vermagic "$k")"; done'
    echo; echo "== the HMD module parameters are in the Image"
    drun -- sh -c "grep -c psl_hmd /stageb/out/export/emu-hmd/lib/modules/$rel/modules.builtin.modinfo || true"
    drun -- sh -c "tr -c '[:print:]' '\n' < /stageb/out/export/emu-hmd/Image | grep -c 'psl_non_desktop' || true"
    echo; echo "== modprobe --show-depends"
    for m in virtio_blk zram $(cd "$kdir/extra" && ls ./*.ko | sed 's|\./||; s/\.ko$//'); do
      printf '%-24s ' "$m"
      drun -- modprobe -d /stageb/out/export/emu-hmd -S "$rel" --show-depends --ignore-install "$m" 2>&1 |
        sed "s|insmod /stageb/out/export/emu-hmd/lib/modules/$rel/|insmod |" | tr '\n' ' '
      echo
    done
    echo; echo "== export"; ls -l "$root"; cat "$root/EXPORT-INFO.txt"
    echo; echo "== export_id re-derived (must match EXPORT-INFO.txt)"
    want=$(sed -n 's/^export_id=//p' "$root/EXPORT-INFO.txt")
    got=$(cd "$root" && find . -type f ! -name SHA256SUMS \
            ! -name EXPORT-INFO.txt | LC_ALL=C sort \
          | xargs shasum -a 256 | shasum -a 256 | cut -c1-64)
    if [ -n "$want" ] && [ "$want" = "$got" ]; then
      echo "OK $got"
    else
      echo "non-OK export_id: EXPORT-INFO says ${want:-<missing>}, tree is $got"
    fi
    # The export records which model the tree was exported ALONGSIDE. It is
    # not an input to the guest image (the kernel and the modules do not
    # depend on the QEMU model), so a re-freeze of the model leaves it stale
    # unless the export is written again - and a stale line is worse than no
    # line, because someone reads it to say which model they ran against
    # (B18g/M3 hit exactly that). Say so here rather than let it pass quietly.
    echo; echo "== model_build_id vs qemu/MODEL_VERSION"
    mwant=$(sed -n 's/^model_build_id=//p' "$root/EXPORT-INFO.txt")
    mgot=$(sed -n 's/^build_id=//p' "$STAGEB_DIR/qemu/MODEL_VERSION" \
           2>/dev/null || true)
    if [ -n "$mwant" ] && [ "$mwant" = "$mgot" ]; then
      echo "OK $mgot"
    else
      echo "non-OK model_build_id: EXPORT-INFO says ${mwant:-<missing>}," \
           "the model is now ${mgot:-<missing>};" \
           "re-run 'b11-hmd-build.sh modtree' to export it again"
    fi
  } > "$LOGP-verify.log" 2>&1 || rc=$?
  grep -E '^(==|\(none|non-OK)' "$LOGP-verify.log" >&2
  log "verify: $LOGP-verify.log (rc=$rc)"
  return "$rc"
}

cmd_all() { cmd_prepare; cmd_src; cmd_kernel; cmd_drivers; cmd_modtree; cmd_verify; }

# Builder VM backend: host-only steps here, the rest in the VM (see the header)
if [ "${PSL_IN_BUILDER:-0}" != 1 ] && [ "${PSL_BUILD_BACKEND:-builder}" = builder ]; then
  source "$HERE/builder-host.sh"
  case "${1:-}" in
    prepare) "cmd_$1"; exit $? ;;
    src|config|kernel|drivers|modtree|verify) builder_job b11 "$1"; exit $? ;;
    all) cmd_prepare; builder_job b11 src kernel drivers modtree verify; exit $? ;;
    install) builder_install b11; exit $? ;;
  esac
fi

case "${1:-}" in
  prepare|src|config|kernel|drivers|modtree|verify|all) "cmd_$1" ;;
  *) sed -n '3,/^set -uo/{/^set -uo/!p;}' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
