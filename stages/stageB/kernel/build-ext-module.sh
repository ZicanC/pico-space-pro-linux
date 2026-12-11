#!/usr/bin/env bash
# Build an out-of-tree kernel module (Kbuild file + sources) against the stage B test kernel.
#
#   build-ext-module.sh <src-dir> <out-dir> [base|debug] [make args...]
#
#   <src-dir>   directory with a Kbuild (or Makefile) and the sources; must be below stageb-qemu.
#               It is never written to: the sources are copied to <out-dir>/build first.
#   <out-dir>   below stageb-qemu (normally out/...): receives build/ (objects), the *.ko files,
#               Module.symvers and build.log.
#   variant     base (default) or debug; the kernel must have been built with build-kernel.sh.
#   make args   passed through to kbuild, e.g. W=1 (extra warnings), C=1 (sparse on the files
#               that are recompiled), C=2 (sparse on all files), V=1,
#               KBUILD_EXTRA_SYMBOLS=/stageb/out/.../Module.symvers (container path).
#
# Environment: INCREMENTAL=1 keeps <out-dir>/build from the previous run (default: fresh copy).
#              WERROR=1 fails the build when the log contains a compiler or sparse warning.
#              KMI_STRICT=1 fails the build when a module imports a symbol that an unsigned module
#              may not import on the stock GKI (see "KMI check" below; default: report only).
#              Enforced for the base variant only: debug builds import KASAN/lockdep/DMA-debug
#              helpers (__asan_*, mutex_lock_nested, ...) that no production kernel exports.
#              KMI_STRICT=1 also fails fast, before compiling, when the selected kernel lacks
#              CONFIG_AUXILIARY_BUS or one of the auxiliary bus exports (both variants).
#
# KMI check: the test kernel is built without TRIM_UNUSED_KSYMS, so it exports more than the stock
# GKI. The stock kernel lets an unsigned module import only (a) symbols listed in the Image's
# permitted_symbol_imports[] (out/modbuild/stock-permitted-imports.txt, recovered by the modbuild
# task) and (b) symbols exported by other unsigned modules; anything else is refused with EACCES
# ("Protected symbol"). Each undefined symbol of each .ko is therefore looked up in that list, in
# the Module.symvers of this build and in every KBUILD_EXTRA_SYMBOLS file (our other modules).
# Misses are classified as "protected" (exported by the stock kernel or a signed GKI module but not
# permitted: EACCES on stock) or "absent" (not exported by the stock kernel at all, typically
# trimmed by TRIM_UNUSED_KSYMS, e.g. auxiliary_find_device). If the permitted list is missing, the
# check falls back to all stock exports (out/modbuild/Module.symvers), as before.
#
# Auxiliary bus: the stage B drivers bind as PCI parent + auxiliary devices. The kernel must have
# CONFIG_AUXILIARY_BUS=y (kernel/Kconfig.stageb) and export auxiliary_device_init,
# __auxiliary_device_add, __auxiliary_driver_register and auxiliary_driver_unregister (all four are
# also exported and permitted on the stock GKI; auxiliary_find_device is not).
#
# The kernel tree (docker volume psl-stageb-kbuild) is mounted read-only: an external module
# build cannot modify it, and this also proves that the pruned object tree is sufficient.
# Every produced .ko is checked for the vermagic of the selected kernel.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() { sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed '$d; s/^# \{0,1\}//'; exit "${1:-2}"; }

# ------------------------------------------------------------------------- container side
if [ "${1:-}" = --in-container ]; then
  shift
  SRC_DIR=$1 OUT=$2 VARIANT=$3; shift 3
  V=6.12.58
  KSRC=/kbuild/linux-$V
  KO=/kbuild/out-$VARIANT
  B=$OUT/build
  log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
  die() { log "ERROR: $*"; exit 1; }

  [ -f "$KO/.stageb-stamp" ] || die "kernel variant '$VARIANT' is not built (no $KO/.stageb-stamp); run kernel/build-kernel.sh $VARIANT"
  [ -f "$KO/Module.symvers" ] || die "$KO/Module.symvers missing"
  info=/stageb/out/kernel/$VARIANT/build-info.txt
  [ -f "$info" ] && grep -qx "input_stamp=$(cat "$KO/.stageb-stamp")" "$info" ||
    die "$KO does not belong to the artefacts in out/kernel/$VARIANT (stamp mismatch); rebuild the kernel"
  rel=$(cat "$KO/include/config/kernel.release")
  want_vm="$rel SMP preempt mod_unload modversions aarch64"

  # Auxiliary bus present? (fail fast with KMI_STRICT=1, before anything is compiled)
  aux_syms="auxiliary_device_init __auxiliary_device_add __auxiliary_driver_register auxiliary_driver_unregister"
  aux_missing=""
  for s in $aux_syms; do
    awk -F'\t' -v s="$s" '$2 == s { f = 1 } END { exit !f }' "$KO/Module.symvers" || aux_missing+=" $s"
  done
  grep -qx 'CONFIG_AUXILIARY_BUS=y' "$KO/.config" || aux_missing+=" (CONFIG_AUXILIARY_BUS not =y)"
  if [ -n "$aux_missing" ]; then
    msg="kernel $rel lacks the auxiliary bus:$aux_missing; rebuild it with kernel/build-kernel.sh $VARIANT (Kconfig.stageb selects AUXILIARY_BUS)"
    [ "${KMI_STRICT:-0}" = 1 ] && die "KMI_STRICT=1: $msg"
    log "WARNING: $msg"
  else
    log "aux: CONFIG_AUXILIARY_BUS=y, exports present: $aux_syms"
  fi

  # KBUILD_EXTRA_SYMBOLS=... among the make arguments (space separated list): exports of our
  # other (unsigned) modules, legitimate imports on the stock kernel too.
  extra_symvers=()
  for a in "$@"; do
    case "$a" in
      KBUILD_EXTRA_SYMBOLS=*)
        for f in ${a#KBUILD_EXTRA_SYMBOLS=}; do
          [ -f "$f" ] || die "KBUILD_EXTRA_SYMBOLS file not found: $f (give a container path, /stageb/...)"
          extra_symvers+=("$f")
        done ;;
    esac
  done

  mkdir -p "$OUT"
  if [ "${INCREMENTAL:-0}" != 1 ]; then rm -rf "$B"; fi
  mkdir -p "$B"
  cp -a "$SRC_DIR"/. "$B"/
  rm -f "$OUT"/*.ko

  log "extmod: $SRC_DIR -> $OUT against $KO ($rel), make args: ${*:-none}"
  set +e
  make -C "$KSRC" O="$KO" ARCH=arm64 LLVM=-19 M="$B" "$@" modules > "$OUT/build.log" 2>&1
  rc=$?
  set -e
  cat "$OUT/build.log"
  [ "$rc" -eq 0 ] || die "make failed (exit $rc), see $OUT/build.log"

  nwarn=$(grep -cE '(warning|error):' "$OUT/build.log" || true)
  mapfile -t kos < <(cd "$B" && find . -name '*.ko' | sort)
  [ "${#kos[@]}" -gt 0 ] || die "no .ko produced"
  for k in "${kos[@]}"; do
    cp "$B/$k" "$OUT/"
    vm=$(modinfo -F vermagic "$B/$k")
    [ "$vm" = "$want_vm" ] || die "$k: vermagic '$vm' != '$want_vm'"
    log "extmod: $(basename "$k") $(stat -c %s "$B/$k") bytes, vermagic '$vm', depends '$(modinfo -F depends "$B/$k")'"
  done
  cp "$B/Module.symvers" "$OUT/Module.symvers"

  stock_symvers=/stageb/out/modbuild/Module.symvers
  stock_permitted=/stageb/out/modbuild/stock-permitted-imports.txt
  nkmi=0
  if [ -f "$stock_permitted" ] || [ -f "$stock_symvers" ]; then
    allowed=$(mktemp)
    if [ -f "$stock_permitted" ]; then
      kmi_ref="the stock permitted-import list ($(wc -l < "$stock_permitted") symbols)"
      cat "$stock_permitted" > "$allowed"
    else
      kmi_ref="all stock exports (permitted-import list missing: protected symbols are not detected)"
      cut -f2 "$stock_symvers" > "$allowed"
    fi
    cut -f2 "$B/Module.symvers" ${extra_symvers[@]+"${extra_symvers[@]}"} >> "$allowed"
    log "kmi: allowed imports = $kmi_ref + exports of this build + ${#extra_symvers[@]} KBUILD_EXTRA_SYMBOLS file(s)"
    for k in "${kos[@]}"; do
      miss=$(llvm-nm-19 -u "$B/$k" | awk '{print $NF}' | sort -u | grep -vxF -f "$allowed" || true)
      n=$(printf '%s' "$miss" | grep -c . || true)
      nkmi=$((nkmi + n))
      detail=""
      for s in $miss; do
        if [ -f "$stock_symvers" ] && awk -F'\t' -v s="$s" '$2 == s { f = 1 } END { exit !f }' "$stock_symvers"; then
          detail+=" $s(protected)"
        else
          detail+=" $s(absent)"
        fi
      done
      log "kmi: $(basename "$k"): $(llvm-nm-19 -u "$B/$k" | wc -l) undefined symbols, $n not importable by an unsigned module on the stock GKI${detail:+:$detail}"
    done
    rm -f "$allowed"
    if [ "${KMI_STRICT:-0}" = 1 ] && [ "$nkmi" -ne 0 ]; then
      [ "$VARIANT" = base ] || log "kmi: KMI_STRICT=1 is not enforced for the $VARIANT variant (instrumentation symbols); check against base"
      [ "$VARIANT" != base ] || die "KMI_STRICT=1 and $nkmi imported symbols are not importable on the stock GKI (protected = EACCES, absent = not exported)"
    fi
  else
    log "kmi: neither $stock_permitted nor $stock_symvers found, KMI check skipped"
  fi
  log "extmod: $nwarn warning/error lines in the build log"
  if [ "${WERROR:-0}" = 1 ] && [ "$nwarn" -ne 0 ]; then die "WERROR=1 and the build log has warnings"; fi
  log "EXTMOD-DONE ${#kos[@]} module(s) for $rel"
  exit 0
fi

# ------------------------------------------------------------------------------ host side
source "$HERE/../env.sh"
[ $# -ge 2 ] || usage 2
SRC_DIR=$1 OUT=$2; shift 2
VARIANT=base
case "${1:-}" in base|debug) VARIANT=$1; shift ;; esac

# host path below stageb-qemu -> the same path inside the container (/stageb/...)
to_container() {
  local p
  case "$1" in /*) p=$1 ;; *) p=$PWD/$1 ;; esac
  mkdir -p "$p" 2>/dev/null || true
  p="$(cd "$p" && pwd -P)"
  case "$p" in
    "$(cd "$STAGEB_DIR" && pwd -P)"/*) echo "/stageb/${p#"$(cd "$STAGEB_DIR" && pwd -P)"/}" ;;
    *) die "path must be below $STAGEB_DIR: $1" ;;
  esac
}
[ -d "$SRC_DIR" ] || die "source directory not found: $SRC_DIR"
[ -f "$SRC_DIR/Kbuild" ] || [ -f "$SRC_DIR/Makefile" ] || die "$SRC_DIR has neither Kbuild nor Makefile"
csrc=$(to_container "$SRC_DIR")
cout=$(to_container "$OUT")

docker volume inspect psl-stageb-kbuild >/dev/null 2>&1 || die "docker volume psl-stageb-kbuild missing: run kernel/build-kernel.sh first"
drun -v psl-stageb-kbuild:/kbuild:ro -e INCREMENTAL="${INCREMENTAL:-0}" -e WERROR="${WERROR:-0}" \
     -e KMI_STRICT="${KMI_STRICT:-0}" -- \
  /stageb/kernel/build-ext-module.sh --in-container "$csrc" "$cout" "$VARIANT" "$@"
