#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# setup-ack.sh - prepare (idempotently) the build tree for out-of-tree modules that load into
# the UNMODIFIED stock GKI kernel "6.12.58-android16-6-maybe-dirty-4k".
#
#   setup-ack.sh [--reset]       --reset: re-extract the source and rebuild the tree
#
# Steps (each one is skipped when its result is already in place):
#   1. ACK source: tag android16-6.12.58_r00 of kernel/common, tarball from gitiles
#      (cache/ack/).  gitiles tarballs are not byte-reproducible, so the content is verified
#      against the git tree id of the tag's commit (tools/git_tree_hash.py).
#   2. stock ABI recovered from the stock Image + stock modules (tools/stock_abi.py ->
#      out/modbuild/: Module.symvers with the stock CRCs, export/permit/protect lists, BTF).
#   3. stock IKCONFIG extracted from the Image (tools/extract_ikconfig.py).
#   4. docker volume psl-stageb-ack: extract to /ack/src, apply patches/*.patch (stock-compat
#      Kconfig + struct layouts), Kconfig symbols of the vendor tree via KCONFIG_EXT_PREFIX
#      (compat/Kconfig.ext), O=/ack/out/stock: stock config + olddefconfig, localversion so that
#      kernelrelease is identical, modules_prepare, recovered Module.symvers.
#   5. checks: kernelrelease/vermagic, config difference vs stock (logged).
#
# Log: logs/p0-modbuild-setup.log (every run is appended, container output included).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ACK_TAG=android16-6.12.58_r00
ACK_COMMIT=bb362a4b5ee3881ccfd3a565d7560dee2c7155e6      # gitiles: refs/tags/android16-6.12.58_r00
ACK_TREE=9d7e746931e984a911078180818795d7f4e88d62        # "tree" of that commit
ACK_URL=https://android.googlesource.com/kernel/common/+archive/refs/tags/$ACK_TAG.tar.gz
STOCK_RELEASE=6.12.58-android16-6-maybe-dirty-4k
STOCK_VERMAGIC="$STOCK_RELEASE SMP preempt mod_unload modversions aarch64"
RESET=${RESET:-0}
[ "${1:-}" = "--reset" ] && RESET=1

# ---------------------------------------------------------------- host side
if [ ! -e /.dockerenv ]; then
  # shellcheck source=../../env.sh
  source "$HERE/../../env.sh"
  stageb_docker_gate          # ACK 的构建树在 Docker 卷 psl-stageb-ack 里：原厂模块的研究，没有不用 Docker 的版本
  LOG=$LOG_DIR/p0-modbuild-setup.log
  echo >> "$LOG"   # appended: the log keeps the history of runs
  exec > >(tee -a "$LOG") 2>&1
  echo "# setup-ack.sh $(date -u +%FT%TZ)"
  ensure_base_image

  # 1. tarball
  TB=$CACHE_DIR/ack/$ACK_TAG.tar.gz
  mkdir -p "$CACHE_DIR/ack"
  if [ ! -f "$TB" ]; then
    log "download $ACK_URL"
    curl -fL --retry 3 -o "$TB.part" "$ACK_URL" 2> "$CACHE_DIR/ack/dl.log"
    mv "$TB.part" "$TB"
    rm -f "$CACHE_DIR/ack/$ACK_TAG.verified"
  fi
  sha=$(shasum -a 256 "$TB" | cut -d' ' -f1)
  echo "tarball: $(basename "$TB") $(stat -f %z "$TB") bytes sha256 $sha"
  if [ "$(cat "$CACHE_DIR/ack/$ACK_TAG.verified" 2>/dev/null)" != "$sha $ACK_TREE" ]; then
    log "verify git tree id of the tarball content (expect $ACK_TREE)"
    got=$(drun -- python3 -I /stageb/stock/modbuild/tools/git_tree_hash.py "/stageb/cache/ack/$ACK_TAG.tar.gz" \
          | sed -n 's/.*tree=\([0-9a-f]*\).*/\1/p')
    [ "$got" = "$ACK_TREE" ] || die "tree id mismatch: got '$got', want $ACK_TREE"
    echo "$sha $ACK_TREE" > "$CACHE_DIR/ack/$ACK_TAG.verified"
  fi
  echo "tree id $ACK_TREE verified (tag $ACK_TAG = commit $ACK_COMMIT)"

  # 2./3. stock ABI and config (inputs referenced by path, outputs under out/modbuild only)
  A=$OUT_DIR/modbuild
  mkdir -p "$A"
  if [ ! -s "$A/Module.symvers" ] || [ ! -s "$A/stock-permitted-imports.txt" ] || [ ! -s "$A/stock-vmlinux.btf" ]; then
    log "recover the stock ABI (stock_abi.py)"
    drun -- python3 -I /stageb/stock/modbuild/tools/stock_abi.py --image /fw/boot/boot/kernel \
      --moddir vendor_dlkm=/fwfs/vendor_dlkm/lib/modules --moddir system_dlkm=/fwfs/system_dlkm/lib/modules \
      --moddir vendor_boot=/fw/boot/vendor_boot/vendor_ramdisk00.d/lib/modules --out /stageb/out/modbuild \
      > "$LOG_DIR/p0-modbuild-stock-abi.log" 2>&1 || die "stock_abi.py failed, see logs/p0-modbuild-stock-abi.log"
  fi
  tail -1 "$LOG_DIR/p0-modbuild-stock-abi.log"
  drun -- python3 -I /stageb/stock/modbuild/tools/extract_ikconfig.py /fw/boot/boot/kernel > "$A/stock.config.new"
  if cmp -s "$A/stock.config.new" "$A/stock.config"; then rm "$A/stock.config.new"; else mv "$A/stock.config.new" "$A/stock.config"; fi
  SA=$PSL_WORK/stageA/kernel-test/stock-gki-6.12.58-android16.config
  if [ -f "$SA" ]; then
    cmp -s "$SA" "$A/stock.config" && echo "stock.config == IKCONFIG of the Image == $(basename "$SA")" \
      || echo "WARNING: stock.config differs from $SA"
  fi

  # 4./5. container side, volume psl-stageb-ack
  docker volume inspect psl-stageb-ack > /dev/null 2>&1 || docker volume create psl-stageb-ack > /dev/null
  drun --name "psl-stageb-acksetup-$$" -v psl-stageb-ack:/ack -e RESET=$RESET -- \
    /stageb/stock/modbuild/setup-ack.sh
  echo "# done $(date -u +%FT%TZ)"
  exit 0
fi

# ----------------------------------------------------------- container side
SRC=/ack/src OBJ=/ack/out/stock COMPAT=/ack/compat
P=/stageb/stock/modbuild
MK=(make -C "$SRC" O="$OBJ" ARCH=arm64 LLVM=-19 KCONFIG_EXT_PREFIX="$COMPAT/" -j4)

if [ "${RESET:-0}" = 1 ]; then
  echo "reset: removing $SRC $OBJ"
  rm -rf "$SRC" "$OBJ"
fi

# extract
if [ "$(cat "$SRC/.psl-tree" 2>/dev/null)" != "$ACK_TREE" ]; then
  echo "extract $ACK_TAG -> $SRC"
  rm -rf "$SRC" "$OBJ"
  mkdir -p "$SRC"
  tar -xzf "/stageb/cache/ack/$ACK_TAG.tar.gz" -C "$SRC"
  # disk: drop what an arm64 module build never reads (Documentation except its Kconfig,
  # sources of other architectures; arch/arm stays: the arm64 compat vDSO build uses arch/arm/vdso)
  find "$SRC/Documentation" -mindepth 1 -maxdepth 1 ! -name Kconfig -exec rm -rf {} +
  # (their Kconfig files and syscall tables stay: generic Kconfig files and
  # scripts/checksyscalls.sh read some of them)
  for d in "$SRC"/arch/*/; do
    case "$(basename "$d")" in arm|arm64) ;; *) find "$d" -type f ! -name 'Kconfig*' ! -name '*.tbl' -delete ;; esac
  done
  echo "$ACK_TREE" > "$SRC/.psl-tree"
fi

# patches: applied in order; a patch that reverse-applies cleanly is already in
for p in "$P"/patches/*.patch; do
  if patch -d "$SRC" -p1 -R --dry-run -s -f < "$p" > /dev/null 2>&1; then
    echo "patch already applied: $(basename "$p")"
  else
    echo "apply: $(basename "$p")"
    patch -d "$SRC" -p1 -s -f --no-backup-if-mismatch < "$p" \
      || { echo "patch $(basename "$p") does not apply; run setup-ack.sh --reset" >&2; exit 1; }
  fi
done
mkdir -p "$COMPAT"
cp "$P/compat/Kconfig.ext" "$COMPAT/Kconfig.ext"

# configure + modules_prepare (stamp = hash of every input)
stamp=$(cat /stageb/out/modbuild/stock.config "$COMPAT/Kconfig.ext" "$P"/patches/*.patch \
          /stageb/out/modbuild/Module.symvers "$0" | sha256sum | cut -c1-64)
if [ "$(cat "$OBJ/.psl-stamp" 2>/dev/null)" != "$stamp" ]; then
  echo "configure $OBJ"
  mkdir -p "$OBJ"
  cp /stageb/out/modbuild/stock.config "$OBJ/.config"
  # kernelrelease = 6.12.58 + localversion file + CONFIG_LOCALVERSION ("-4k"); there is no .git,
  # so setlocalversion adds nothing else.  The stock build stamped "-android16-6-maybe-dirty".
  echo "-android16-6-maybe-dirty" > "$OBJ/localversion"
  "${MK[@]}" -s olddefconfig
  "${MK[@]}" -s modules_prepare
  cp /stageb/out/modbuild/Module.symvers "$OBJ/Module.symvers"
  # CONFIG_MODULE_SIG_PROTECT_LIST="protected_module_names_list": kleaf's list of the signed
  # GKI modules (modpost -p).  Rebuilt from the signed stock modules; it only marks those
  # module names in modpost, an external module is never on it.
  awk -F'\t' '!/^#/ && $4 == "1" { print $3 }' /stageb/out/modbuild/stock-modules.tsv | sort -u \
    > "$OBJ/protected_module_names_list"
  echo "$stamp" > "$OBJ/.psl-stamp"
else
  echo "build tree up to date (stamp $stamp)"
fi

# checks
rel=$(cat "$OBJ/include/config/kernel.release")
uts=$(sed -n 's/#define UTS_RELEASE "\(.*\)"/\1/p' "$OBJ/include/generated/utsrelease.h")
echo "kernelrelease: $rel"
[ "$rel" = "$STOCK_RELEASE" ] && [ "$uts" = "$STOCK_RELEASE" ] || { echo "kernelrelease mismatch" >&2; exit 1; }
cmp -s "$OBJ/Module.symvers" /stageb/out/modbuild/Module.symvers || { echo "Module.symvers is not the recovered one" >&2; exit 1; }
echo "Module.symvers: $(wc -l < "$OBJ/Module.symvers") lines (recovered stock CRCs)"
echo "== config difference: stock IKCONFIG (-) vs build tree (+)"
python3 -I "$P/tools/config_diff.py" /stageb/out/modbuild/stock.config "$OBJ/.config" | tee /stageb/out/modbuild/config-diff.txt
echo "== toolchain"
clang-19 --version | head -1
ld.lld-19 --version | head -1
echo "vermagic expected: $STOCK_VERMAGIC"
du -sh "$SRC" "$OBJ" 2>/dev/null
