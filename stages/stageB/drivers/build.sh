#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# drivers/build.sh {mainline|stock} [module...] [-- extra make args]
#
# Builds the clean-room drivers in dependency order, chaining the Module.symvers of
# every module built before through KBUILD_EXTRA_SYMBOLS. Outputs:
#   out/drivers/mainline/<module>/        (base kernel; DEBUG=1: out/drivers/mainline-debug/)
#   out/drivers/stock/<module>/           (+ check.txt of stock/modbuild/tools/check_ko.py)
#   out/drivers/.stage/<target>/<module>/ staged sources (module dir + include/ +
#                                          psl_compat.h + generated psl_target.mk + patches applied)
#   logs/drivers-build-<target>.log       (DRV_LOG=path overrides)
#
# mainline: kernel/build-ext-module.sh <stage> <out> base|debug W=1 C=1 with WERROR=1 and
#           KMI_STRICT=1 (every import must be importable by an unsigned module on the stock
#           GKI: permitted list or an export of the chained psl modules). Exception:
#           psl_virtio_rpmsg_bus (mainline-only, never loaded on stock; it imports the
#           protected rpmsg_ns_register_device) builds with KMI_STRICT=0 (report only). The
#           debug variant is report-only inside kernel/build-ext-module.sh.
# stock:    stock/modbuild/build-ext-module.sh --extra-symbols ... <stage> <out>; the module is
#           compiled with -DCONFIG_PSL_STOCK_GKI and must pass check_ko.py (no FAIL).
#
# Modules (dependency order; targets):
#   psl_vivian_pci psl_vivian_mbox psl_liteipc        both
#   psl_virtio_rpmsg_bus                              mainline only
#   psl_vivian_virtio psl_literpc psl_litequeue       both
#   psl_copro_testctl                                 stock only (imports stock copro_pcie)
# Naming modules builds only those (their dependencies must have been built before).
#
# Environment: DEBUG=1 (mainline: debug kernel variant), DRV_LOG=<log file>,
#              DRV_W="W=1 C=1" (mainline make flags; set empty to drop W=1/sparse).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../env.sh
source "$HERE/../env.sh"

usage() { sed -n '3,30p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 2; }

ORDER=(psl_vivian_pci psl_vivian_mbox psl_liteipc psl_virtio_rpmsg_bus psl_vivian_virtio
       psl_literpc psl_litequeue psl_copro_testctl)
applies_to() {  # module target -> 0 if the module is built for target
  case "$1" in
    psl_virtio_rpmsg_bus) [ "$2" = mainline ] ;;
    psl_copro_testctl) [ "$2" = stock ] ;;
    *) return 0 ;;
  esac
}

[ $# -ge 1 ] || usage
TARGET=$1; shift
case "$TARGET" in mainline|stock) ;; -h|--help) usage ;; *) die "target must be mainline or stock" ;; esac
mods=()
while [ $# -gt 0 ] && [ "$1" != "--" ]; do mods+=("$1"); shift; done
[ "${1:-}" = "--" ] && shift
EXTRA_MAKE=("$@")

VARIANT=base
OUTNAME=$TARGET
if [ "$TARGET" = mainline ] && [ "${DEBUG:-0}" = 1 ]; then VARIANT=debug; OUTNAME=mainline-debug; fi
if [ "$TARGET" = stock ] && [ "${DEBUG:-0}" = 1 ]; then die "DEBUG=1 only exists for the mainline target"; fi
DRV_W="${DRV_W-W=1 C=1}"
OUT="$OUT_DIR/drivers/$OUTNAME"
STAGE_ROOT="$OUT_DIR/drivers/.stage/$OUTNAME"
LOG="${DRV_LOG:-$LOG_DIR/drivers-build-$OUTNAME.log}"
mkdir -p "$OUT" "$STAGE_ROOT" "$(dirname "$LOG")"

if [ ${#mods[@]} -eq 0 ]; then
  for m in "${ORDER[@]}"; do applies_to "$m" "$TARGET" && mods+=("$m"); done
fi
for m in "${mods[@]}"; do
  printf '%s\n' "${ORDER[@]}" | grep -qx -- "$m" || die "unknown module: $m"
  applies_to "$m" "$TARGET" || die "$m is not built for the $TARGET target"
done

# ------------------------------------------------------------------ preconditions
if [ "$TARGET" = mainline ]; then
  cfg="$OUT_DIR/kernel/$VARIANT/config"
  [ -f "$cfg" ] || die "no $cfg: build the kernel first (kernel/build-kernel.sh $VARIANT)"
  grep -qx 'CONFIG_AUXILIARY_BUS=y' "$cfg" ||
    die "$cfg lacks CONFIG_AUXILIARY_BUS=y: the psl modules need the auxiliary bus (rebuild the kernel)"
fi
STOCK_EXT_DIR="$OUT_DIR/drivers/stock/.extsyms"
if [ "$TARGET" = stock ]; then
  # Module.symvers fragment of the stock copro_pcie exports (CRCs from the stock ABI dump)
  mkdir -p "$STOCK_EXT_DIR"
  tsv="$OUT_DIR/modbuild/stock-module-exports.tsv"
  [ -f "$tsv" ] || die "missing $tsv (stock ABI dump of the modbuild task)"
  awk -F'\t' 'BEGIN{OFS="\t"} $5=="copro_pcie" {
      print $2, $1, "copro_pcie", ($3=="1" ? "EXPORT_SYMBOL_GPL" : "EXPORT_SYMBOL"), $4 }' "$tsv" \
    > "$STOCK_EXT_DIR/copro_pcie.symvers"
  [ -s "$STOCK_EXT_DIR/copro_pcie.symvers" ] || die "no copro_pcie exports in $tsv"
fi

# ------------------------------------------------------------------------ helpers
host_to_c() { echo "/stageb/${1#"$STAGEB_DIR"/}"; }

stage_module() {  # module -> staged dir
  local m=$1 st="$STAGE_ROOT/$1" p
  rm -rf "$st"; mkdir -p "$st"
  cp -a "$HERE/$m/." "$st/"
  rm -rf "$st/patches"
  cp -a "$HERE/include" "$st/include"
  cp "$HERE/psl_compat.h" "$st/"
  if [ -d "$HERE/$m/patches" ]; then
    for p in "$HERE/$m/patches"/*.patch; do
      [ -e "$p" ] || continue
      patch -p1 -F0 -N -s -d "$st" < "$p" || die "$m: patches/$(basename "$p") does not apply"
      echo "  $m: applied patches/$(basename "$p")"
    done
  fi
  if [ "$TARGET" = stock ]; then
    cat > "$st/psl_target.mk" <<'EOF'
# generated by drivers/build.sh: stock GKI target
PSL_TARGET := stock
ccflags-y += -DCONFIG_PSL_STOCK_GKI=1
ifeq ($(findstring android,$(KERNELRELEASE)),)
$(error psl: stock target but KERNELRELEASE=$(KERNELRELEASE))
endif
EOF
  else
    cat > "$st/psl_target.mk" <<'EOF'
# generated by drivers/build.sh: mainline (stageb) target
PSL_TARGET := mainline
ifneq ($(findstring android,$(KERNELRELEASE)),)
$(error psl: mainline target but KERNELRELEASE=$(KERNELRELEASE))
endif
EOF
  fi
  echo "$st"
}

chain_symvers() {  # module -> Module.symvers files of the modules before it (built ones)
  local m=$1 x
  for x in "${ORDER[@]}"; do
    [ "$x" = "$m" ] && break
    applies_to "$x" "$TARGET" || continue
    if [ -s "$OUT/$x/Module.symvers" ]; then
      echo "$OUT/$x/Module.symvers"
    elif [ -f "$OUT/$x/Module.symvers" ]; then
      :   # module without exports
    else
      echo "MISSING:$x"
    fi
  done
}

# --------------------------------------------------------------------------- build
{
  echo "# drivers/build.sh $TARGET${DEBUG:+ DEBUG=$DEBUG} ${mods[*]}  $(date -u +%FT%TZ)"
  if [ "$TARGET" = mainline ]; then
    echo "# kernel $(cat "$OUT_DIR/kernel/$VARIANT/kernelrelease") image_sha256 $(sed -n 's/^image_sha256=//p' "$OUT_DIR/kernel/$VARIANT/build-info.txt" | cut -c1-16) AUXILIARY_BUS=y"
  else
    echo "# stock GKI via stock/modbuild (ACK tree in volume psl-stageb-ack), check_ko.py per module"
  fi
} | tee "$LOG"
fail=0
results=()
for m in "${mods[@]}"; do
  echo "=== $m ($TARGET/$VARIANT)" | tee -a "$LOG"
  chain=()
  while IFS= read -r c; do chain+=("$c"); done < <(chain_symvers "$m")
  for c in ${chain[@]+"${chain[@]}"}; do
    case "$c" in MISSING:*) die "$m needs ${c#MISSING:} built first for $TARGET (run without module names)";; esac
  done
  st=$(stage_module "$m" | tee -a "$LOG" | tail -n 1)
  modlog="$OUT/$m.log"
  mkdir -p "$OUT/$m"
  rc=0
  if [ "$TARGET" = mainline ]; then
    extra_c=()
    for c in ${chain[@]+"${chain[@]}"}; do extra_c+=("$(host_to_c "$c")"); done
    margs=()
    # shellcheck disable=SC2206
    [ -n "$DRV_W" ] && margs+=($DRV_W)
    [ ${#extra_c[@]} -gt 0 ] && margs+=("KBUILD_EXTRA_SYMBOLS=${extra_c[*]}")
    kmi=1
    if [ "$m" = psl_virtio_rpmsg_bus ]; then kmi=0; fi
    WERROR=1 KMI_STRICT=$kmi "$STAGEB_DIR/kernel/build-ext-module.sh" "$st" "$OUT/$m" "$VARIANT" \
      ${margs[@]+"${margs[@]}"} ${EXTRA_MAKE[@]+"${EXTRA_MAKE[@]}"} > "$modlog" 2>&1 || rc=$?
    echo "  KMI_STRICT=$kmi" | tee -a "$LOG"
    grep -E 'extmod: |kmi: |EXTMOD-DONE|ERROR' "$modlog" | sed 's/^/  /' | tee -a "$LOG" || true
  else
    eargs=()
    for c in ${chain[@]+"${chain[@]}"}; do eargs+=(--extra-symbols "$c"); done
    if [ "$m" = psl_copro_testctl ]; then
      eargs+=(--extra-symbols "$STOCK_EXT_DIR/copro_pcie.symvers")
    fi
    "$STAGEB_DIR/stock/modbuild/build-ext-module.sh" ${eargs[@]+"${eargs[@]}"} "$st" "$OUT/$m" \
      > "$modlog" 2>&1 || rc=$?
    sed 's/^/  /' "$modlog" | grep -vE '^\s+(CC|LD|MODPOST)\b' | tee -a "$LOG" || true
  fi
  ko="$OUT/$m/$m.ko"
  if [ "$rc" = 0 ] && [ -f "$ko" ]; then
    [ -f "$OUT/$m/Module.symvers" ] || : > "$OUT/$m/Module.symvers"
    results+=("$m OK $(wc -c < "$ko" | tr -d ' ') bytes")
  else
    [ "$rc" = 0 ] && rc=5
    results+=("$m FAIL rc=$rc (log $modlog)")
    tail -n 30 "$modlog" | sed 's/^/  | /' | tee -a "$LOG"
    fail=1
    break
  fi
done
{
  echo "=== summary ($TARGET/$VARIANT)"
  printf '  %s\n' "${results[@]}"
  if [ "$fail" = 0 ]; then echo "DRIVERS-BUILD: PASS ${#results[@]} module(s)"; else echo "DRIVERS-BUILD: FAIL"; fi
} | tee -a "$LOG"
exit "$fail"
