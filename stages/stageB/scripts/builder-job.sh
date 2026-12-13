#!/bin/bash
# SPDX-License-Identifier: MIT
#
# builder-job.sh - the stage B emu / emu-hmd kernel builds inside the Builder VM (M5.8).
# Started by b10k-build.sh / b11-hmd-build.sh on the host through "psl builder job"; not by hand.
#
#   builder-job.sh b10k <step>...     steps of b10k-build.sh: kernel drivers modtree verify
#   builder-job.sh b11 <step>...      steps of b11-hmd-build.sh: src kernel drivers modtree verify
#
# The host has already run the steps that need git or nothing at all (b10k restore/prepare,
# b11 prepare) in WORK. Here:
#   1. a writable working copy of the stage B tree on the cache disk (/var/cache/psl/build/stageb/
#      tree): env.sh, scripts/, qemu/MODEL_VERSION and the inputs under out/ are synced from WORK
#      (/psl/src/stageb-qemu, read-only); what the builds write (out/b10k|b11/{kernel,drivers},
#      out/export/<variant>, logs/) stays there between jobs, like the docker volume did
#   2. the docker mount points in a mount namespace of their own (stageA/builder/vrun.sh):
#      /stageb = that tree, /kbuild = /var/cache/psl/build/stageb/kbuild (the psl-stageb-kbuild
#      volume), /kcache = stageA/cache/kernel (read-only)
#   3. the build script itself, unchanged, with PSL_IN_BUILDER=1 (it then sources builder-env.sh:
#      drun runs commands directly) and the Builder VM's LLVM: LLVM_SUFFIX=-23, i.e. clang-23,
#      ld.lld-23, llvm-*-23 (links to Arch's clang/LLVM 23 in a shim directory)
#   4. the results are copied to $PSL_OUT/{b10k|b11,export,logs}; the host collects them.
set -euo pipefail
: "${PSL_OUT:?run by psl builder job}"
WHICH=${1:?b10k|b11}; shift
[ $# -gt 0 ] || { echo "builder-job.sh: no steps" >&2; exit 2; }
SRC=/psl/src/stageb-qemu
B=/var/cache/psl/build/stageb
T=$B/tree
KB=$B/kbuild
SHIM=$B/llvm-shim
# freed blocks go back to the host only through discard: fstrim the cache disk when the job ends
trap 'sudo -n fstrim /var/cache/psl >/dev/null 2>&1 || true' EXIT
log() { printf '[stageb-job %s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
die() { log "ERROR: $*"; exit 1; }

case "$WHICH" in
  b10k) SCRIPT=b10k-build.sh; VARIANT=emu;     DIRS="out/b10k/kdir out/b10k/ddir" ;;
  b11)  SCRIPT=b11-hmd-build.sh; VARIANT=emu-hmd; DIRS="out/b10k/kdir out/b10k/ddir out/b11/kdir out/b11/ddir out/export/emu" ;;
  *) die "unknown build '$WHICH'" ;;
esac
mkdir -p "$T" "$KB"

# 1. working copy: inputs from WORK (the outputs of earlier jobs stay)
mkdir -p "$T/out/export" "$T/qemu" "$T/logs"
rsync -a --delete "$SRC/scripts/" "$T/scripts/"
cp "$SRC/env.sh" "$T/env.sh"
[ ! -f "$SRC/qemu/MODEL_VERSION" ] || cp "$SRC/qemu/MODEL_VERSION" "$T/qemu/MODEL_VERSION"
for d in out/export/src $DIRS; do
  [ -d "$SRC/$d" ] || die "missing $SRC/$d (run the host-side steps first)"
  mkdir -p "$T/$d"; rsync -a --delete "$SRC/$d/" "$T/$d/"
done
# out/modbuild (the stock ABI dump) is only read by the drivers' "stock" target; the emu builds use
# "mainline". Carry it along when it is there, never require it: a clean checkout has no stock inputs
if [ -d "$SRC/out/modbuild" ]; then mkdir -p "$T/out/modbuild"; rsync -a --delete "$SRC/out/modbuild/" "$T/out/modbuild/"; fi

# LLVM 23 under the versioned names kbuild's LLVM=-23 expects
mkdir -p "$SHIM"
for t in clang clang++ ld.lld /usr/bin/llvm-*; do
  case $t in /usr/bin/llvm-\*) continue ;; /usr/bin/*) t=${t#/usr/bin/}; [[ $t =~ -[0-9]*$ ]] && continue ;; esac
  ln -sfn "/usr/bin/$t" "$SHIM/$t-23"
done
V=$(clang --version | sed -n 's/^clang version \([0-9]*\).*/\1/p' | head -n1)
[ "$V" = 23 ] || die "the shim says -23 but clang is version $V"

# drivers/build.sh builds with W=1 C=1 (sparse), like the docker image
case " $* " in *" drivers "*) command -v sparse >/dev/null ||
  die "sparse is not installed in the Builder VM (the driver build runs C=1): add it to devtools/builder/packages.txt" ;; esac

# 2.+3.
JOBS=${JOBS:-$(nproc)}
log "$SCRIPT $* (variant $VARIANT): $(clang --version | head -n1), $JOBS jobs, tree $T"
for step in "$@"; do
  bash /psl/src/stageA/builder/vrun.sh -v "$T:/stageb" -v "$KB:/kbuild" -v /psl/src/stageA/cache/kernel:/kcache:ro \
    -e PATH="$SHIM:/usr/local/sbin:/usr/local/bin:/usr/bin:/usr/bin/core_perl" -e LLVM_SUFFIX=-23 -e JOBS="$JOBS" \
    -e PSL_COMPOSITOR_DIR=/psl/src/compositor \
    -w /stageb -- bash "/stageb/scripts/$SCRIPT" "$step" || die "$SCRIPT $step failed"
done

# 4. results
O=$PSL_OUT
case "$WHICH" in
  b10k) mkdir -p "$O/b10k/kernel" "$O/b10k/drivers"
        [ ! -d "$T/out/b10k/kernel/emu" ] || cp -a "$T/out/b10k/kernel/emu" "$O/b10k/kernel/"
        for d in mainline-emu mainline/emu; do
          [ ! -d "$T/out/b10k/drivers/$d" ] || { mkdir -p "$O/b10k/drivers/$(dirname "$d")"; cp -a "$T/out/b10k/drivers/$d" "$O/b10k/drivers/$d"; }
        done ;;
  b11)  mkdir -p "$O/b11/kernel" "$O/b11/drivers"
        [ ! -d "$T/out/b11/kernel/emu-hmd" ] || cp -a "$T/out/b11/kernel/emu-hmd" "$O/b11/kernel/"
        for d in mainline-emu-hmd mainline/emu-hmd; do
          [ ! -d "$T/out/b11/drivers/$d" ] || { mkdir -p "$O/b11/drivers/$(dirname "$d")"; cp -a "$T/out/b11/drivers/$d" "$O/b11/drivers/$d"; }
        done ;;
esac
[ ! -d "$T/out/export/$VARIANT" ] || { mkdir -p "$O/export"; cp -a "$T/out/export/$VARIANT" "$O/export/"; }
mkdir -p "$O/logs"; cp -a "$T"/logs/b1[01]-* "$O/logs/" 2>/dev/null || true
{ echo "builder_kernel=$(uname -r)"; clang --version | head -n1; ld.lld --version; pacman -Q clang lld llvm kmod 2>/dev/null; } > "$O/toolchain.txt"
log "done: $(cd "$O" && find . -type f | wc -l) files in the job output"
