#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# b12-build-ap.sh - build the AP side of the stage B12 display path
# (docs/b12-display-rpc.md section 7):
#
#   scripts/b12-build-ap.sh kmod      the /dev/bd_display0 stand-in, out-of-tree against the
#                                     emu kernel  -> out/b12/kmod/psl_bddisplay.ko
#   scripts/b12-build-ap.sh kmod-hmd  the same module against the emu-hmd kernel variant, so the
#                                     DRM-lease path can run node -> serve -> 0x5003 as well
#                                     -> out/b12/kmod-emu-hmd/psl_bddisplay.ko
#   scripts/b12-build-ap.sh tools     psl-vst-ap (LiteRPC display client) and a local copy of
#                                     the compositor's psl-bddisplay, both static aarch64
#                                     -> out/b12/bin/
#   scripts/b12-build-ap.sh all       all of the above (kmod-hmd is skipped when the emu-hmd
#                                     kernel has not been built)
#
# Nothing here touches the emu kernel or the exported module tree: the module is built
# out-of-tree against out/b10k (scripts/b10k-build.sh must have built that; emu-hmd against
# out/b11, built by scripts/b11-hmd-build.sh), and the two binaries go to out/b12/bin for the
# guest run script to pick up. The source in kmod/bd-display is the SAME for both variants -
# only the kernel it is compiled against differs, so the two .ko differ in vermagic and in the
# symbol versions they import, and each one only loads on its own kernel.
#
# psl-bddisplay belongs to the compositor module (compositor/src/psl-bddisplay/). It is
# COMPILED HERE UNCHANGED, read-only, so that the guest run can exercise the real tool
# against the stand-in node; the source is never edited and never copied into stage B.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/.." && pwd)"
export OUT_DIR="$S/out/b12"
export PSL_ENV_SH="$S/env.sh"
# shellcheck source=../env.sh
source "$S/env.sh"

B12=$S/out/b12
KDIR=$S/out/b10k/kdir
KDIR_HMD=$S/out/b11/kdir
LOGP=$LOG_DIR/b12
# the compositor tool, outside stage B: compositor/src/psl-bddisplay/psl-bddisplay.c.
# In the repo the module sits at stages/stageB, in the build copy next to stageb-qemu.
COMP_SRC=
for d in ${PSL_COMPOSITOR_DIR:-} "$S/../../compositor" "$S/../compositor"; do
  [ -n "$d" ] && [ -f "$d/src/psl-bddisplay/psl-bddisplay.c" ] || continue
  COMP_SRC=$d/src/psl-bddisplay/psl-bddisplay.c
  break
done
COMP_SRC=${COMP_SRC:-$S/../compositor/src/psl-bddisplay/psl-bddisplay.c}

mkdir -p "$B12"

say() { printf '[b12] %s\n' "$*"; }

# build kmod/bd-display out of tree: $1 = variant, $2 = kdir, $3 = out-root (both host paths)
build_kmod() {
  local variant=$1 kdir=$2 root=$3 out=$B12/kmod${4:-}
  local root_c="/stageb/${root#"$S/"}" kdir_c="/stageb/${kdir#"$S/"}"
  rm -rf "$out"
  say "building kmod/bd-display against the $variant kernel"
  PSL_ENV_SH="$S/env.sh" KDIR_C="$kdir_c" OUT_ROOT_C="$root_c" \
    bash "$kdir/build-ext-module.sh" "$S/kmod/bd-display" "$out" "$variant" \
    > "$LOGP-kmod${4:-}.log" 2>&1 ||
      { tail -20 "$LOGP-kmod${4:-}.log"; die "module build failed, see $LOGP-kmod${4:-}.log"; }
  [ -f "$out/psl_bddisplay.ko" ] || die "no psl_bddisplay.ko in $out"
  say "psl_bddisplay.ko ($variant) $(stat -f%z "$out/psl_bddisplay.ko" 2>/dev/null ||
      stat -c%s "$out/psl_bddisplay.ko") bytes, vermagic $(
      strings "$out/psl_bddisplay.ko" | grep -m1 '^vermagic=' | cut -d= -f2)"
}

cmd_kmod() {
  [ -x "$KDIR/build-ext-module.sh" ] ||
    die "no out/b10k/kdir: run scripts/b10k-build.sh prepare first"
  [ -f "$S/out/b10k/kernel/emu/config" ] ||
    die "the emu kernel is not built: scripts/b10k-build.sh kernel"
  build_kmod emu "$KDIR" "$S/out/b10k"
}

# The emu-hmd variant lives in its own tree (out/b11, scripts/b11-hmd-build.sh) with its own
# kdir, whose build-ext-module.sh accepts the variant name. Missing tree -> skip, not an error:
# the lease path is optional and the emu module above is what the default run uses.
cmd_kmod_hmd() {
  if [ ! -x "$KDIR_HMD/build-ext-module.sh" ] || [ ! -f "$S/out/b11/kernel/emu-hmd/config" ]; then
    say "SKIP kmod-hmd: no emu-hmd kernel (scripts/b11-hmd-build.sh all builds it)"
    return 0
  fi
  build_kmod emu-hmd "$KDIR_HMD" "$S/out/b11" -emu-hmd
}

cmd_tools() {
  local comp=no
  mkdir -p "$B12/bin"
  [ "${PSL_BUILD_BACKEND:-builder}" = builder ] || ensure_base_image
  if [ -f "$COMP_SRC" ]; then
    rm -f "$B12/psl-bddisplay.readonly.c"   # the copy is 0444: a rebuild must replace it
    cp "$COMP_SRC" "$B12/psl-bddisplay.readonly.c"
    chmod 0444 "$B12/psl-bddisplay.readonly.c"
    comp=yes
  else
    say "WARNING: $COMP_SRC not found: the guest run will test the node with a"
    say "         local ioctl caller only, not with the compositor's own tool"
  fi
  say "building psl-vst-ap$([ $comp = yes ] && echo ' + psl-bddisplay')"
  if [ "${PSL_BUILD_BACKEND:-builder}" = builder ]; then
    # M5.9: in the Builder VM (scripts/b12-tools-job.sh), no Docker. The job writes the two
    # programs to its output and "--collect" moves them into out/b12/bin/
    local rel
    case "$B12/bin" in "$PSL_WORK"/*) rel=${B12#"$PSL_WORK"/}/bin ;; *) die "$B12 is not below PSL_WORK=$PSL_WORK" ;; esac
    (cd "$PSL_WORK/devtools" && PSL_WORK="$PSL_WORK" python3 bin/psl builder job --start \
       --name stageb-b12-tools --collect "$rel" stageb-qemu/scripts/b12-tools-job.sh "$comp") > "$LOGP-tools.log" 2>&1 ||
      { tail -20 "$LOGP-tools.log"; die "tool build failed, see $LOGP-tools.log"; }
    grep -a '^sha256' "$LOGP-tools.log" | sed 's/^/[b12] /'
    return 0
  fi
  drun -e SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-1700000000}" -e COMP="$comp" -- bash -c '
    set -euo pipefail
    cd /stageb
    gcc -static -O2 -std=gnu11 -Wall -Wextra -Werror \
        -o out/b12/bin/psl-vst-ap.tmp userspace/vst/psl-vst-ap.c
    mv out/b12/bin/psl-vst-ap.tmp out/b12/bin/psl-vst-ap
    if [ "$COMP" = yes ]; then
      gcc -static -O2 -std=gnu11 -Wall -Wextra \
          -o out/b12/bin/psl-bddisplay.tmp out/b12/psl-bddisplay.readonly.c
      mv out/b12/bin/psl-bddisplay.tmp out/b12/bin/psl-bddisplay
    fi
    for f in out/b12/bin/*; do echo "sha256 $(sha256sum "$f" | cut -c1-16)  $f"; done
  ' > "$LOGP-tools.log" 2>&1 || { tail -20 "$LOGP-tools.log"; die "tool build failed, see $LOGP-tools.log"; }
  grep -a '^sha256' "$LOGP-tools.log" | sed 's/^/[b12] /'
}

case "${1:-all}" in
  kmod)     cmd_kmod ;;
  kmod-hmd) cmd_kmod_hmd ;;
  tools)    cmd_tools ;;
  all)      cmd_kmod; cmd_kmod_hmd; cmd_tools ;;
  *)        die "usage: b12-build-ap.sh [kmod|kmod-hmd|tools|all]" ;;
esac
