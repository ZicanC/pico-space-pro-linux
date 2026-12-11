#!/bin/bash
# Runs inside the psl-stageb-base container; started by build-kernel.sh, not by hand.
#
#   /stageb  stageb-qemu (bind mount, rw)         /kcache  linux tarball + signature (ro)
#   /kbuild  docker volume psl-stageb-kbuild: pristine source tree and the O= directories
#
# Steps: verify the tarball signature and unpack it once -> generate the .config in a scratch
# directory and assert it -> (skip if nothing changed) -> build Image + modules with clang/lld
# -> export the artefacts to /stageb/out/kernel/<variant> -> prune the O= directory down to
# what external module builds need -> prove that an external module still builds.
set -euo pipefail

VARIANT=${1:?usage: in-container-build.sh base|debug [all|config]}
MODE=${2:-all}
V=${KERNEL_VERSION:-6.12.58}
J=${KERNEL_JOBS:-4}
LLVM_SUFFIX=${LLVM_SUFFIX:--19}
FORCE=${FORCE:-0}                  # 1: rebuild even if the configuration did not change
KEEP_OBJECTS=${KEEP_OBJECTS:-0}    # 1: do not prune the O= directory (kernel hacking)

KDIR=/stageb/kernel
W=/kbuild
SRC=$W/linux-$V
KO=$W/out-$VARIANT
CFG=$W/cfg-$VARIANT                # scratch O= directory used only to generate the .config
WRAP=$W/Kconfig.stageb             # mainline top-level Kconfig + $KDIR/Kconfig.stageb (see that file)
OUT=/stageb/out/kernel/$VARIANT
STAGEA_FRAGMENT=${STAGEA_FRAGMENT:-}   # optional: path of the stage A original, to report drift

# Fixed values: two builds of the same inputs give the same Image.
export KBUILD_BUILD_TIMESTAMP='Thu Nov 13 00:00:00 UTC 2025'
export KBUILD_BUILD_USER=psl
export KBUILD_BUILD_HOST=stageb
export LC_ALL=C TZ=UTC

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
die() { log "ERROR: $*"; exit 1; }

case "$VARIANT" in base|debug) ;; *) die "unknown variant '$VARIANT'";; esac
case "$MODE" in all|config) ;; *) die "unknown mode '$MODE'";; esac
[ -d "$W" ] || die "$W is not mounted (docker volume psl-stageb-kbuild)"

# kmake <O-dir> <make args...>
kmake() {
  local o=$1; shift
  make -C "$SRC" O="$o" ARCH=arm64 LLVM="$LLVM_SUFFIX" KBUILD_KCONFIG="$WRAP" "$@"
}

# ------------------------------------------------------------------------------------------
# 1. Source: PGP-verify the tarball (same method as stage A), unpack once
# ------------------------------------------------------------------------------------------
verify_and_extract() {
  local tar=/kcache/linux-$V.tar.xz sig=/kcache/linux-$V.tar.sign stamp=$W/.src-$V.stamp sha
  [ -f "$tar" ] && [ -f "$sig" ] || die "missing $tar or $sig (stage A downloads them)"
  sha=$(sha256sum "$tar" | cut -d' ' -f1)
  if [ -d "$SRC" ] && [ -f "$stamp" ] && grep -qx "sha256 $sha" "$stamp"; then
    log "source: $SRC present; tarball sha256 matches the one verified earlier ($sha)"
    return 0
  fi
  # Greg Kroah-Hartman, stable release signing key. The key is fetched over WKD (fallback:
  # keyserver); what is trusted is the pinned fingerprint, not the transport.
  local fpr=647F28654894E3BD457199BE38DBBDC86092693E st
  GNUPGHOME=$(mktemp -d); export GNUPGHOME
  st=$(mktemp)
  log "source: fetching the stable signing key and verifying linux-$V.tar.sign"
  gpg -q --auto-key-locate clear,wkd --locate-keys gregkh@kernel.org >/dev/null 2>&1 ||
    gpg -q --keyserver hkps://keyserver.ubuntu.com --recv-keys "$fpr"
  # The signature covers the uncompressed tar.
  xz -dc "$tar" | gpg --status-fd 1 --verify "$sig" - 2>/dev/null > "$st" || true
  grep -q "VALIDSIG $fpr" "$st" || { cat "$st"; die "kernel tarball signature verification failed"; }
  log "source: signature OK ($(grep -E 'GOODSIG' "$st" | sed 's/^\[GNUPG:\] //'))"
  log "source: unpacking into $SRC"
  rm -rf "$SRC" "$W/.extract-tmp" "$W"/out-* "$W"/cfg-*
  mkdir -p "$W/.extract-tmp"
  tar -xf "$tar" -C "$W/.extract-tmp"
  mv "$W/.extract-tmp/linux-$V" "$SRC"
  rmdir "$W/.extract-tmp"
  { echo "sha256 $sha"; grep -E 'GOODSIG|VALIDSIG' "$st"; } > "$stamp"
  rm -rf "$GNUPGHOME" "$st"; unset GNUPGHOME
}

# ------------------------------------------------------------------------------------------
# 2. Configuration
# ------------------------------------------------------------------------------------------
fragments() {
  echo "$KDIR/gki-like.fragment"
  echo "$KDIR/stageb.fragment"
  [ "$VARIANT" != debug ] || echo "$KDIR/debug.fragment"
}

# Print "SYMBOL VALUE" (VALUE = n for "is not set") for every option line of the given files;
# when a symbol appears more than once the last occurrence wins, as in merge_config.sh.
expectations() {
  awk '
    /^CONFIG_[A-Za-z0-9_]+=/ { sym = $0; sub(/=.*/, "", sym); val = substr($0, length(sym) + 2)
                               if (!(sym in want)) order[++n] = sym; want[sym] = val; next }
    /^# CONFIG_[A-Za-z0-9_]+ is not set$/ { sym = $2
                               if (!(sym in want)) order[++n] = sym; want[sym] = "n"; next }
    END { for (i = 1; i <= n; i++) print order[i], want[order[i]] }
  ' "$@"
}

# check_config <.config> <files...>: every expectation must hold, list all that do not.
check_config() {
  local cfg=$1 sym val cur nbad=0 n=0; shift
  while read -r sym val; do
    n=$((n + 1))
    cur=$(grep -E "^$sym=" "$cfg" | head -n1 | cut -d= -f2- || true)
    if [ "$val" = n ]; then
      [ -z "$cur" ] || { log "config: $sym should be off but is '$cur'"; nbad=$((nbad + 1)); }
    else
      [ "$cur" = "$val" ] || { log "config: $sym should be '$val' but is '${cur:-not set}'"; nbad=$((nbad + 1)); }
    fi
  done < <(expectations "$@")
  [ "$nbad" -eq 0 ] || die "$nbad of $n asserted options did not take effect"
  log "config: all $n asserted options took effect"
}

# Everything that is =m and not listed in modules.keep is switched off.
prune_modules() {
  local cfg=$1 keep round extra
  keep=$(grep -Ev '^[[:space:]]*(#|$)' "$KDIR/modules.keep" | paste -sd'|')
  for round in 1 2 3 4; do
    sed -i -E "/^CONFIG_(${keep})=m\$/! s/^(CONFIG_[A-Za-z0-9_]+)=m\$/# \1 is not set/" "$cfg"
    kmake "$(dirname "$cfg")" -s olddefconfig
    extra=$(grep -E '=m$' "$cfg" | grep -Ev "^CONFIG_(${keep})=m\$" || true)
    [ -n "$extra" ] || return 0
  done
  die "options outside modules.keep are still =m: $(echo "$extra" | tr '\n' ' ')"
}

gen_config() {
  local o=$1
  rm -rf "$o"; mkdir -p "$o"
  # Top-level Kconfig used for this build: the mainline one plus our appendix. A nested
  # "source Kconfig" is not possible because the mainline file starts with a mainmenu statement.
  local tmp; tmp=$(mktemp)
  cat "$SRC/Kconfig" "$KDIR/Kconfig.stageb" > "$tmp"
  cmp -s "$tmp" "$WRAP" || cp "$tmp" "$WRAP"
  rm -f "$tmp"
  kmake "$o" -s defconfig
  # All SoC platforms off (same expression as stage A): only generic drivers remain.
  sed -i -E 's/^(CONFIG_ARCH_(ACTIONS|AIROHA|SUNXI|ALPINE|APPLE|BCM[A-Z0-9_]*|BERLIN|BITMAIN|EXYNOS|SPARX5|K3|LG1K|HISI|KEEMBAY|MEDIATEK|MESON|MVEBU|NXP|LAYERSCAPE|MXC|S32|MA35|NPCM|QCOM|REALTEK|RENESAS|ROCKCHIP|SEATTLE|INTEL_SOCFPGA|STM32|SYNQUACER|TEGRA|SPRD|THUNDER|THUNDER2|UNIPHIER|VEXPRESS|VISCONTI|XGENE|ZYNQMP|SOPHGO|CIX|BLAIZE|NPCM|MXC|EXYNOS|TESLA_FSD|PENSANDO|AXIADO|R9A[A-Z0-9_]*))=y/# \1 is not set/' "$o/.config"
  local frags; mapfile -t frags < <(fragments)
  # merge_config.sh creates its temporary files in the current directory: run it in $o so
  # that the source tree stays untouched. -m: only merge, olddefconfig is run below.
  (cd "$o" && "$SRC/scripts/kconfig/merge_config.sh" -m -O . .config "${frags[@]}") > "$o/merge_config.log" 2>&1 ||
    { cat "$o/merge_config.log"; die "merge_config.sh failed"; }
  log "config: merged $(printf '%s ' "${frags[@]##*/}"); $(grep -c 'redefined by fragment' "$o/merge_config.log" || true) values redefined by a later fragment"
  kmake "$o" -s olddefconfig
  prune_modules "$o/.config"
  check_config "$o/.config" "$KDIR/stageb.fragment" $([ "$VARIANT" != debug ] || echo "$KDIR/debug.fragment") "$KDIR/config.expect"
  # No SoC platform may be left on: check against the list in arch/arm64/Kconfig.platforms
  # rather than trusting the expression above to know every platform.
  local left
  left=$(awk '/^config ARCH_/ {print "CONFIG_" $2 "=y"}' "$SRC/arch/arm64/Kconfig.platforms" | grep -Fxf - "$o/.config" || true)
  [ -z "$left" ] || die "SoC platform options still enabled: $(echo "$left" | tr '\n' ' ')"
  log "config: $(grep -c '=y$' "$o/.config") options =y, $(grep -c '=m$' "$o/.config") =m: $(grep '=m$' "$o/.config" | sed 's/^CONFIG_//; s/=m$//' | tr '\n' ' ')"
  log "config: $(grep -E '^CONFIG_(CC_VERSION_TEXT|LOCALVERSION)=' "$o/.config" | tr '\n' ' ')"
}

# Everything the result depends on, hashed: used to skip a rebuild when nothing changed.
input_stamp() {
  { sha256sum < "$1"
    cat "$W/.src-$V.stamp"
    "clang$LLVM_SUFFIX" --version | head -n1
    "ld.lld$LLVM_SUFFIX" --version
    echo "$KBUILD_BUILD_TIMESTAMP|$KBUILD_BUILD_USER|$KBUILD_BUILD_HOST|$V|$VARIANT"
  } | sha256sum | cut -d' ' -f1
}

# ------------------------------------------------------------------------------------------
# 3. Artefacts
# ------------------------------------------------------------------------------------------
export_artefacts() {
  local rel ko name deps f
  rel=$(cat "$KO/include/config/kernel.release")
  rm -rf "$OUT/modules"; mkdir -p "$OUT/modules"
  cp "$KO/arch/arm64/boot/Image" "$OUT/Image"
  cp "$KO/.config" "$OUT/config"
  cp "$KO/System.map" "$OUT/System.map"
  cp "$KO/Module.symvers" "$OUT/Module.symvers"
  cp "$WRAP" "$OUT/Kconfig.stageb"
  echo "$rel" > "$OUT/kernelrelease"
  # In-tree modules, flat. No debug info is built, so there is nothing to strip.
  while read -r ko; do cp "$KO/$ko" "$OUT/modules/"; done < <(sed 's/\.o$/.ko/' "$KO/modules.order")
  # insmod order (dependencies first), for init scripts without modprobe/depmod.
  : > "$OUT/modules/deps.txt"
  for ko in "$OUT"/modules/*.ko; do
    name=$(basename "$ko" .ko); deps=$(modinfo -F depends "$ko" | tr ',' ' ')
    echo "$name: $deps" >> "$OUT/modules/deps.txt"
    echo "$name $name"
    for f in $deps; do echo "$f $name"; done
  done | tsort | sed 's/$/.ko/' > "$OUT/modules/load-order.txt"
  (cd "$OUT" && sha256sum Image config System.map Module.symvers modules/*.ko > SHA256SUMS)
  log "export: $OUT: Image $(stat -c %s "$OUT/Image") bytes, $(ls "$OUT/modules"/*.ko | wc -l) modules, kernelrelease $rel"
}

# ------------------------------------------------------------------------------------------
# 4. Prune: keep what "make M=..." needs from the O= directory (the same set that the kernel's
#    scripts/package/install-extmod-build takes from the build tree), drop all objects.
#    The source tree stays complete: external modules use its headers through O=, and
#    drivers that need a subsystem-private header can reach it under $(srctree).
# ------------------------------------------------------------------------------------------
prune_objtree() {
  local keep=$KO.keep before after
  before=$(du -sm "$KO" | cut -f1)
  rm -rf "$keep"; mkdir "$keep"
  local e list=()
  for e in .config Makefile source Module.symvers System.map \
           include/config/auto.conf include/config/kernel.release include/generated \
           arch/arm64/include/generated scripts; do
    if [ -e "$KO/$e" ] || [ -L "$KO/$e" ]; then list+=("$e"); else log "prune: note, $e does not exist"; fi
  done
  (cd "$KO" && tar -cf - "${list[@]}") | tar -xf - -C "$keep"
  # vmlinux has symbols but no DWARF; kept compressed for gdb/addr2line against QEMU's gdbstub.
  zstd -q -T1 -10 -o "$keep/vmlinux.zst" "$KO/vmlinux"
  find "$keep/scripts" \( -name '*.o' -o -name '.*.cmd' -o -name '*.a' -o -name '.*.d' -o -name 'modules.order' \) -delete
  rm -rf "$KO"; mv "$keep" "$KO"
  after=$(du -sm "$KO" | cut -f1)
  log "prune: $KO ${before} MiB -> ${after} MiB"
  PRUNE_INFO="objtree_before_prune_mib=$before objtree_after_prune_mib=$after"
}

# A minimal module with an exported symbol, built against the (pruned) tree with the same
# command line that build-ext-module.sh uses. Catches a prune that removed too much.
check_extmod_build() {
  local d=/tmp/extcheck/psl_extcheck
  rm -rf /tmp/extcheck; mkdir -p "$d"
  cat > "$d/psl_extcheck.c" <<'EOF'
// SPDX-License-Identifier: GPL-2.0
#include <linux/module.h>
#include <linux/printk.h>

int psl_extcheck_value(void)
{
	return 42;
}
EXPORT_SYMBOL_GPL(psl_extcheck_value);

static int __init psl_extcheck_init(void)
{
	pr_info("psl_extcheck: %d\n", psl_extcheck_value());
	return 0;
}
module_init(psl_extcheck_init);

static void __exit psl_extcheck_exit(void)
{
}
module_exit(psl_extcheck_exit);

MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("stage B: external module build check");
EOF
  echo 'obj-m := psl_extcheck.o' > "$d/Kbuild"
  make -s -C "$SRC" O="$KO" ARCH=arm64 LLVM="$LLVM_SUFFIX" M="$d" modules > /tmp/extcheck/build.log 2>&1 ||
    { cat /tmp/extcheck/build.log; die "external module build against $KO failed"; }
  local vm want
  vm=$(modinfo -F vermagic "$d/psl_extcheck.ko")
  want="$(cat "$KO/include/config/kernel.release") SMP preempt mod_unload modversions aarch64"
  [ "$vm" = "$want" ] || die "external module vermagic '$vm' != '$want'"
  grep -q 'psl_extcheck_value' "$d/Module.symvers" || die "external module Module.symvers lacks the exported symbol"
  log "extmod-check: psl_extcheck.ko built against $KO, vermagic '$vm'"
  rm -rf /tmp/extcheck
}

write_build_info() {
  {
    echo "variant=$VARIANT"
    echo "kernelrelease=$(cat "$OUT/kernelrelease")"
    echo "source=linux-$V.tar.xz $(head -n1 "$W/.src-$V.stamp")"
    echo "signature=$(grep VALIDSIG "$W/.src-$V.stamp" | sed 's/^\[GNUPG:\] //')"
    echo "compiler=$("clang$LLVM_SUFFIX" --version | head -n1)"
    echo "linker=$("ld.lld$LLVM_SUFFIX" --version)"
    echo "make_args=ARCH=arm64 LLVM=$LLVM_SUFFIX KBUILD_KCONFIG=Kconfig.stageb -j$J Image modules"
    echo "fragments=$(fragments | sed 's|.*/||' | tr '\n' ' ')"
    echo "kbuild_build_timestamp=$KBUILD_BUILD_TIMESTAMP"
    echo "kbuild_build_user_host=$KBUILD_BUILD_USER@$KBUILD_BUILD_HOST"
    echo "input_stamp=$STAMP"
    echo "config_sha256=$(sha256sum < "$OUT/config" | cut -d' ' -f1)"
    echo "image_sha256=$(sha256sum < "$OUT/Image" | cut -d' ' -f1)"
    echo "build_started_utc=$BUILD_T0_ISO"
    echo "build_seconds=$BUILD_SECS"
    echo "build_jobs=$J"
    echo "$PRUNE_INFO" | tr ' ' '\n'
    echo "source_tree_mib=$(du -sm "$SRC" | cut -f1)"
    echo "out_dir_kib=$(du -sk "$OUT" | cut -f1)"
  } > "$OUT/build-info.txt"
}

# ------------------------------------------------------------------------------------------
log "stage B kernel build: variant=$VARIANT mode=$MODE linux-$V jobs=$J $("clang$LLVM_SUFFIX" --version | head -n1)"
if [ -n "$STAGEA_FRAGMENT" ] && [ -f "$STAGEA_FRAGMENT" ]; then
  if tail -n +11 "$KDIR/gki-like.fragment" | cmp -s - "$STAGEA_FRAGMENT"; then
    log "config: gki-like.fragment body is identical to the stage A original"
  else
    log "config: WARNING gki-like.fragment differs from the stage A original ($STAGEA_FRAGMENT)"
  fi
fi
verify_and_extract
gen_config "$CFG"
STAMP=$(input_stamp "$CFG/.config")

if [ "$MODE" = config ]; then
  mkdir -p "$OUT"; cp "$CFG/.config" "$OUT/config.candidate"
  log "config-only run: wrote $OUT/config.candidate (stamp $STAMP)"
  rm -rf "$CFG"
  exit 0
fi

mkdir -p "$OUT"
if [ "$FORCE" != 1 ] && [ -f "$KO/.stageb-stamp" ] && [ "$(cat "$KO/.stageb-stamp")" = "$STAMP" ] &&
   [ -f "$OUT/build-info.txt" ] && grep -qx "input_stamp=$STAMP" "$OUT/build-info.txt" && [ -f "$OUT/Image" ]; then
  rm -rf "$CFG"
  log "up to date: configuration, source and toolchain unchanged since the last build (stamp $STAMP)"
  check_extmod_build
  log "UP-TO-DATE $(cat "$OUT/kernelrelease")"
  exit 0
fi

if [ "$FORCE" != 1 ] && [ -f "$KO/.stageb-built" ] && [ "$(head -n1 "$KO/.stageb-built")" = "$STAMP" ] && [ -f "$KO/vmlinux" ]; then
  # A previous run compiled this exact configuration but stopped before export/prune.
  rm -rf "$CFG"
  BUILD_SECS=$(sed -n 2p "$KO/.stageb-built"); BUILD_T0_ISO=$(sed -n 3p "$KO/.stageb-built")
  log "build: reusing the unpruned objects of an earlier run (built in ${BUILD_SECS}s at $BUILD_T0_ISO)"
else
  # Fresh O= directory holding only the .config: the previous one was pruned and cannot be
  # built incrementally.
  rm -rf "$KO"; mkdir -p "$KO"
  cp "$CFG/.config" "$KO/.config"
  rm -rf "$CFG"

  BUILD_T0=$(date +%s); BUILD_T0_ISO=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  log "build: make -j$J Image modules (O=$KO)"
  kmake "$KO" -j"$J" Image modules
  BUILD_SECS=$(( $(date +%s) - BUILD_T0 ))
  log "build: finished in ${BUILD_SECS}s; objtree $(du -sm "$KO" | cut -f1) MiB, $(find "$KO" -name '*.o' | wc -l) object files"
  # The build must not have changed the configuration behind our back (syncconfig).
  check_config "$KO/.config" "$KDIR/stageb.fragment" $([ "$VARIANT" != debug ] || echo "$KDIR/debug.fragment") "$KDIR/config.expect"
  [ "$(input_stamp "$KO/.config")" = "$STAMP" ] || die ".config changed during the build"
  printf '%s\n%s\n%s\n' "$STAMP" "$BUILD_SECS" "$BUILD_T0_ISO" > "$KO/.stageb-built"
fi

export_artefacts
PRUNE_INFO="objtree_before_prune_mib=$(du -sm "$KO" | cut -f1) objtree_after_prune_mib=not-pruned"
if [ "$KEEP_OBJECTS" = 1 ]; then
  log "prune: skipped (KEEP_OBJECTS=1)"
else
  prune_objtree
fi
write_build_info
echo "$STAMP" > "$KO/.stageb-stamp"
check_extmod_build
log "BUILD-DONE $(cat "$OUT/kernelrelease") in ${BUILD_SECS}s"
