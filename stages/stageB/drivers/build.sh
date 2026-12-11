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
#           debug variant is report-only inside kernel/build-ext-module.sh. psl_dw_edma (HDMA=1,
#           unmodified upstream code) builds without W=1; C=1, WERROR and KMI_STRICT=1 apply.
# stock:    stock/modbuild/build-ext-module.sh --extra-symbols ... <stage> <out>; the module is
#           compiled with -DCONFIG_PSL_STOCK_GKI and must pass check_ko.py (no FAIL).
#
# Modules (dependency order; targets):
#   psl_vivian_pci psl_vivian_mbox psl_liteipc        both
#   psl_virtio_rpmsg_bus                              mainline only
#   psl_vivian_virtio psl_literpc psl_litequeue       both (psl_litequeue also builds
#                                                     psl_vivian_testctl.ko)
#   psl_copro_sensor psl_copro_als                    both (B8 sensor path, docs/b8-driver.md);
#                                                     built and published with the rest but never
#                                                     in modules.list: the default list + these
#                                                     two is modules-sensor.list (SENSOR=1 runs)
#   psl_copro_testctl                                 stock only (imports stock copro_pcie)
#   psl_time_sync                                     both, only with TSYNC=1 in the environment
#                                                     (B8; never in modules.list: the default
#                                                     list + this module is modules.tsync.list)
#                                                     modules-b8.list = modules-sensor.list +
#                                                     this module (the B8 a/b/c matrix runs)
#   psl_dw_edma psl_vivian_hdma psl_hdma_test         both, only with HDMA=1 in the environment
#                                                     (B6, docs/b6-driver.md; never in
#                                                     modules.list: the default list + these
#                                                     three is modules-hdma.list). psl_dw_edma is
#                                                     the unmodified mainline dw-edma core. A
#                                                     build that names only these modules leaves
#                                                     every other list file untouched.
# Naming modules builds the earliest named one AND every later module of the order (the
# dependants), so a changed export can never leave stale modversion CRCs behind. Modules
# before it must have been built before (their published Module.symvers are chained).
#
# Builds go to out/drivers/.build/<target>/ first; only when every module built and the CRC
# self-check (drivers/tools/check-crc.py: each .ko's __versions vs the chained Module.symvers
# of the whole set) passes are the module directories moved into out/drivers/<target>/ (one
# rename per module), so a failed build never clobbers the published set. Then the load
# lists are regenerated (build-initramfs -m format, container paths):
#   out/drivers/mainline/base/modules.list    rpmsg_ns (out/kernel/base) + 9 psl modules
#   out/drivers/mainline/debug/modules.list   same for DEBUG=1 (out/drivers/mainline-debug)
#   out/drivers/stock/modules.list            signed /fwfs rpmsg_ns + virtio_rpmsg_bus + the
#                                             8 psl modules of our stack (not psl_copro_testctl)
# Staged sources never include the module's test/ directory or README.md.
#
# Mainline objects are built with KCFLAGS=-ffile-prefix-map=<build dir>/= so that a rebuild
# into another output root gives byte-identical .ko files (checked by sha256).
# Environment: DEBUG=1 (mainline: debug kernel variant), DRV_LOG=<log file>,
#              DRV_W="W=1 C=1" (mainline make flags; set empty to drop W=1/sparse).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../env.sh
source "$HERE/../env.sh"

usage() { sed -n '3,/^set -euo/{/^set -euo/!p;}' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 2; }

ORDER=(psl_vivian_pci psl_vivian_mbox psl_liteipc psl_virtio_rpmsg_bus psl_vivian_virtio
       psl_literpc psl_litequeue psl_copro_sensor psl_copro_als psl_copro_testctl)
SENSOR_MODS=" psl_copro_sensor psl_copro_als "   # opt-in (B8): only in modules-sensor.list
ORDER+=(psl_time_sync)   # opt-in (TSYNC=1): B8 time sync, docs/b8-timesync-driver.md
HDMA_MODS=" psl_dw_edma psl_vivian_hdma psl_hdma_test "   # opt-in (HDMA=1): B6, docs/b6-driver.md
# shellcheck disable=SC2206
ORDER+=($HDMA_MODS)
applies_to() {  # module target -> 0 if the module is built for target
  case "$1" in
    psl_virtio_rpmsg_bus) [ "$2" = mainline ] ;;
    psl_copro_testctl) [ "$2" = stock ] ;;
    psl_time_sync) [ "${TSYNC:-0}" = 1 ] ;;
    psl_dw_edma|psl_vivian_hdma|psl_hdma_test) [ "${HDMA:-0}" = 1 ] ;;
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
# expand to the earliest named module and all of its successors (dependants) in ORDER
first=""
for x in "${ORDER[@]}"; do
  for m in "${mods[@]}"; do [ "$m" = "$x" ] && { first=$x; break 2; }; done
done
mods=()
on=0
for x in "${ORDER[@]}"; do
  [ "$x" = "$first" ] && on=1
  [ "$on" = 1 ] && applies_to "$x" "$TARGET" && mods+=("$x")
done
BUILD_OUT="$OUT_DIR/drivers/.build/$OUTNAME"
rm -rf "$BUILD_OUT"; mkdir -p "$BUILD_OUT"
built() { local x; for x in "${mods[@]}"; do [ "$x" = "$1" ] && return 0; done; return 1; }
symvers_of() { if built "$1"; then echo "$BUILD_OUT/$1/Module.symvers"; else echo "$OUT/$1/Module.symvers"; fi; }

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
  rm -rf "$st/patches" "$st/test" "$st/README.md"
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
    # psl_time_sync imports nothing from the psl_copro_* modules (they need not be built)
    [ "$m" = psl_time_sync ] && case "$x" in psl_copro_*) continue ;; esac
    # the HDMA modules import from psl_vivian_pci and from each other only
    case "$HDMA_MODS" in *" $m "*)
      case "$x" in psl_vivian_pci) ;; *) case "$HDMA_MODS" in *" $x "*) ;; *) continue ;; esac ;; esac ;;
    esac
    local sv; sv=$(symvers_of "$x")
    if [ -s "$sv" ]; then
      echo "$sv"
    elif [ -f "$sv" ]; then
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
  modlog="$BUILD_OUT/$m.log"
  mkdir -p "$BUILD_OUT/$m"
  rc=0
  if [ "$TARGET" = mainline ]; then
    extra_c=()
    for c in ${chain[@]+"${chain[@]}"}; do extra_c+=("$(host_to_c "$c")"); done
    margs=()
    # psl_dw_edma is unmodified upstream code: default warning level as in-tree (W=1 flags two
    # unused static inlines of dw-edma-core.c under clang), sparse and WERROR stay on
    w=$DRV_W; [ "$m" = psl_dw_edma ] && w=${w//W=1/}
    # shellcheck disable=SC2206
    [ -n "${w// /}" ] && margs+=($w)
    [ ${#extra_c[@]} -gt 0 ] && margs+=("KBUILD_EXTRA_SYMBOLS=${extra_c[*]}")
    # path-independent objects: kernel/build-ext-module.sh compiles in <out>/build (M=), so
    # __FILE__ and debug paths would embed the output root; map it away (P3 fix V12)
    margs+=("KCFLAGS=-ffile-prefix-map=$(host_to_c "$BUILD_OUT/$m/build")/=")
    kmi=1
    if [ "$m" = psl_virtio_rpmsg_bus ]; then kmi=0; fi
    WERROR=1 KMI_STRICT=$kmi "$STAGEB_DIR/kernel/build-ext-module.sh" "$st" "$BUILD_OUT/$m" "$VARIANT" \
      ${margs[@]+"${margs[@]}"} ${EXTRA_MAKE[@]+"${EXTRA_MAKE[@]}"} > "$modlog" 2>&1 || rc=$?
    echo "  KMI_STRICT=$kmi" | tee -a "$LOG"
    grep -E 'extmod: |kmi: |EXTMOD-DONE|ERROR' "$modlog" | sed 's/^/  /' | tee -a "$LOG" || true
  else
    eargs=()
    for c in ${chain[@]+"${chain[@]}"}; do eargs+=(--extra-symbols "$c"); done
    if [ "$m" = psl_copro_testctl ]; then
      eargs+=(--extra-symbols "$STOCK_EXT_DIR/copro_pcie.symvers")
    fi
    "$STAGEB_DIR/stock/modbuild/build-ext-module.sh" ${eargs[@]+"${eargs[@]}"} "$st" "$BUILD_OUT/$m" \
      > "$modlog" 2>&1 || rc=$?
    sed 's/^/  /' "$modlog" | grep -vE '^\s+(CC|LD|MODPOST)\b' | tee -a "$LOG" || true
  fi
  ko="$BUILD_OUT/$m/$m.ko"
  if [ "$rc" = 0 ] && [ -f "$ko" ]; then
    [ -f "$BUILD_OUT/$m/Module.symvers" ] || : > "$BUILD_OUT/$m/Module.symvers"
    results+=("$m OK $(wc -c < "$ko" | tr -d ' ') bytes")
  else
    [ "$rc" = 0 ] && rc=5
    results+=("$m FAIL rc=$rc (log $modlog)")
    tail -n 30 "$modlog" | sed 's/^/  | /' | tee -a "$LOG"
    fail=1
    break
  fi
done
# ------------------------------------------------- CRC self-check of the whole set, publish
if [ "$fail" = 0 ]; then
  sv_args=() kos=()
  for x in "${ORDER[@]}"; do
    applies_to "$x" "$TARGET" || continue
    d=$OUT/$x; built "$x" && d=$BUILD_OUT/$x
    [ -f "$d/Module.symvers" ] || continue        # never built for this target yet
    sv_args+=(--symvers "$d/Module.symvers")
    for k in "$d"/*.ko; do [ -f "$k" ] && kos+=("$k"); done
  done
  [ "$TARGET" = stock ] && sv_args+=(--symvers "$STOCK_EXT_DIR/copro_pcie.symvers")
  echo "=== modversion self-check (each .ko vs the chained Module.symvers)" | tee -a "$LOG"
  if ! python3 "$HERE/tools/check-crc.py" "${sv_args[@]}" "${kos[@]}" > "$BUILD_OUT/crc.txt" 2>&1; then
    fail=1; results+=("CRC self-check FAILED: nothing published")
  fi
  sed 's/^/  /' "$BUILD_OUT/crc.txt" | tee -a "$LOG"
  rm -f "$BUILD_OUT/crc.txt"
fi
if [ "$fail" = 0 ]; then
  for m in "${mods[@]}"; do
    rm -rf "$OUT/$m.old"
    [ -d "$OUT/$m" ] && mv "$OUT/$m" "$OUT/$m.old"
    mv "$BUILD_OUT/$m" "$OUT/$m"
    mv "$BUILD_OUT/$m.log" "$OUT/$m.log"
    rm -rf "$OUT/$m.old"
  done
  rmdir "$BUILD_OUT" 2>/dev/null || true
  # load lists (build-initramfs -m format)
  gen_list() {  # file header-comment rpmsg-lines...
    local f=$1 hdr=$2 x k; shift 2
    mkdir -p "$(dirname "$f")"
    {
      echo "# generated by drivers/build.sh $TARGET${DEBUG:+ DEBUG=$DEBUG} $(date -u +%FT%TZ): $hdr"
      printf '%s\n' "$@"
      for x in "${ORDER[@]}"; do
        applies_to "$x" "$TARGET" || continue
        [ "$x" = psl_copro_testctl ] && continue      # stock-stack helper (config a), not ours
        [ "$x" = psl_time_sync ] && continue          # opt-in: only in modules.tsync.list
        [ "$x" = psl_virtio_rpmsg_bus ] && continue   # listed in the bus lines
        case "$SENSOR_MODS" in *" $x "*) continue ;; esac   # opt-in: only in modules-sensor.list
        case "$HDMA_MODS" in *" $x "*) continue ;; esac     # opt-in: only in modules-hdma.list
        for k in "$x" psl_vivian_testctl; do
          [ "$k" = psl_vivian_testctl ] && [ "$x" != psl_litequeue ] && continue
          [ -f "$OUT/$x/$k.ko" ] || die "gen_list: $OUT/$x/$k.ko missing"
          host_to_c "$OUT/$x/$k.ko"
        done
      done
    } > "$f.tmp" && mv "$f.tmp" "$f"
    echo "  wrote $(host_to_c "$f") ($(grep -vc '^#' "$f") modules)" | tee -a "$LOG"
  }
  # a build of the HDMA modules alone (they are last in ORDER) changes no other module:
  # the existing lists stay as they are, byte for byte
  hdma_only=0
  case "$HDMA_MODS" in *" ${mods[0]} "*) hdma_only=1 ;; esac
  if [ "$hdma_only" = 1 ]; then
    :
  elif [ "$TARGET" = mainline ]; then
    gen_list "$OUT_DIR/drivers/mainline/$VARIANT/modules.list" "mainline $VARIANT, clean-room stack" \
      "$(host_to_c "$OUT_DIR/kernel/$VARIANT/modules/rpmsg_ns.ko")" "$(host_to_c "$OUT/psl_virtio_rpmsg_bus/psl_virtio_rpmsg_bus.ko")"
  else
    gen_list "$OUT_DIR/drivers/stock/modules.list" "stock GKI, signed rpmsg bus + clean-room stack (config c)" \
      /fwfs/system_dlkm/lib/modules/rpmsg_ns.ko /fwfs/system_dlkm/lib/modules/virtio_rpmsg_bus.ko
  fi
  # opt-in B8 sensor list: the default list + psl_copro_sensor.ko + psl_copro_als.ko
  # (written once both exist for this target)
  if [ "$hdma_only" = 0 ] && [ -f "$OUT/psl_copro_sensor/psl_copro_sensor.ko" ] && [ -f "$OUT/psl_copro_als/psl_copro_als.ko" ]; then
    sl=$OUT_DIR/drivers/mainline/$VARIANT/modules.list; [ "$TARGET" = mainline ] || sl=$OUT_DIR/drivers/stock/modules.list
    { cat "$sl"; for x in $SENSOR_MODS; do host_to_c "$OUT/$x/$x.ko"; done; } > "${sl%.list}-sensor.list.tmp" &&
      mv "${sl%.list}-sensor.list.tmp" "${sl%.list}-sensor.list"
    echo "  wrote $(host_to_c "${sl%.list}-sensor.list") ($(grep -vc '^#' "${sl%.list}-sensor.list") modules)" | tee -a "$LOG"
  fi
  # opt-in B8 time sync list: the default list + psl_time_sync.ko (TSYNC=1 builds only)
  if [ "$hdma_only" = 0 ] && applies_to psl_time_sync "$TARGET" && [ -f "$OUT/psl_time_sync/psl_time_sync.ko" ]; then
    tl=$OUT_DIR/drivers/mainline/$VARIANT/modules.list; [ "$TARGET" = mainline ] || tl=$OUT_DIR/drivers/stock/modules.list
    { cat "$tl"; host_to_c "$OUT/psl_time_sync/psl_time_sync.ko"; } > "${tl%.list}.tsync.list"
    echo "  wrote $(host_to_c "${tl%.list}.tsync.list")" | tee -a "$LOG"
    # B8 matrix list (scripts/b8-run.sh): the sensor list + psl_time_sync.ko
    if [ -f "${tl%.list}-sensor.list" ]; then
      { cat "${tl%.list}-sensor.list"; host_to_c "$OUT/psl_time_sync/psl_time_sync.ko"; } > "${tl%.list}-b8.list"
      echo "  wrote $(host_to_c "${tl%.list}-b8.list") ($(grep -vc '^#' "${tl%.list}-b8.list") modules)" | tee -a "$LOG"
    fi
  fi
  # opt-in B6 HDMA list: the default list + psl_dw_edma.ko + psl_vivian_hdma.ko +
  # psl_hdma_test.ko (HDMA=1 builds only)
  if applies_to psl_dw_edma "$TARGET" && [ -f "$OUT/psl_hdma_test/psl_hdma_test.ko" ]; then
    hl=$OUT_DIR/drivers/mainline/$VARIANT/modules.list; [ "$TARGET" = mainline ] || hl=$OUT_DIR/drivers/stock/modules.list
    [ -f "$hl" ] || die "no $hl: build the default set first"
    { cat "$hl"; for x in $HDMA_MODS; do host_to_c "$OUT/$x/$x.ko"; done; } > "${hl%.list}-hdma.list.tmp" &&
      mv "${hl%.list}-hdma.list.tmp" "${hl%.list}-hdma.list"
    echo "  wrote $(host_to_c "${hl%.list}-hdma.list") ($(grep -vc '^#' "${hl%.list}-hdma.list") modules)" | tee -a "$LOG"
  fi
fi
{
  echo "=== summary ($TARGET/$VARIANT)"
  printf '  %s\n' "${results[@]}"
  if [ "$fail" = 0 ]; then echo "DRIVERS-BUILD: PASS ${#mods[@]} module(s) built and published"; else echo "DRIVERS-BUILD: FAIL (published set unchanged; partial build in $(host_to_c "$BUILD_OUT"))"; fi
} | tee -a "$LOG"
exit "$fail"
