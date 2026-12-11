#!/usr/bin/env bash
# Evidence run for kernel/build-ext-module.sh against the pruned object trees of both variants
# (docker volume mounted read-only): hello_stageb with W=1 C=1 (sparse) and KMI_STRICT=1 must build
# without any warning and with the right vermagic; kmi_neg must be rejected by KMI_STRICT=1 on base
# (KMI_STRICT is not enforced for the debug variant, kmi_neg must build there).
#
# Also: kernel/test/auxbus (auxiliary bus user) must build with KMI_STRICT=1 on both variants, and
# KMI_STRICT=1 must fail fast against a (fake) object tree without the auxiliary bus.
#
#   kernel/test/extmod-check.sh [base|debug|all]     -> logs/kernel-build-extmod.log (EXTMOD_LOG=...)
source "$(dirname "$0")/../../env.sh"
K=$STAGEB_DIR/kernel
case "${1:-all}" in all) variants=(base debug) ;; base|debug) variants=("$1") ;; *) die "usage: $0 [base|debug|all]" ;; esac
LOG=${EXTMOD_LOG:-$LOG_DIR/kernel-build-extmod.log}
fail=0
{
  echo "### build-ext-module.sh evidence run $(date -u +%FT%TZ), build-ext-module.sh sha256 $(shasum -a 256 "$K/build-ext-module.sh" | cut -c1-16)"
  for v in "${variants[@]}"; do
    echo "### [$v] hello_stageb: WERROR=1 KMI_STRICT=1 build-ext-module.sh kernel/test/hello out/kernel/$v/test/hello $v W=1 C=1"
    if WERROR=1 KMI_STRICT=1 bash "$K/build-ext-module.sh" "$K/test/hello" "$OUT_DIR/kernel/$v/test/hello" "$v" W=1 C=1; then
      echo "### [$v] RESULT hello_stageb: PASS"
    else
      echo "### [$v] RESULT hello_stageb: FAIL"; fail=1
    fi
    if [ "$v" = base ]; then
      echo "### [$v] kmi_neg: KMI_STRICT=1 build-ext-module.sh kernel/test/kmi_neg out/kernel/$v/test/kmi_neg $v (must fail)"
      if KMI_STRICT=1 bash "$K/build-ext-module.sh" "$K/test/kmi_neg" "$OUT_DIR/kernel/$v/test/kmi_neg" "$v"; then
        echo "### [$v] RESULT kmi_neg: FAIL (was not rejected)"; fail=1
      else
        echo "### [$v] RESULT kmi_neg: PASS (rejected as expected)"
      fi
    else
      echo "### [$v] kmi_neg: KMI_STRICT=1 build-ext-module.sh kernel/test/kmi_neg out/kernel/$v/test/kmi_neg $v (must build, report only)"
      if KMI_STRICT=1 bash "$K/build-ext-module.sh" "$K/test/kmi_neg" "$OUT_DIR/kernel/$v/test/kmi_neg" "$v"; then
        echo "### [$v] RESULT kmi_neg: PASS (built, KMI miss reported)"
      else
        echo "### [$v] RESULT kmi_neg: FAIL"; fail=1
      fi
    fi
    rm -rf "$OUT_DIR/kernel/$v/test/kmi_neg"
    # auxiliary bus (stage B binding model): must build with KMI_STRICT=1 on both variants
    echo "### [$v] auxbus: WERROR=1 KMI_STRICT=1 build-ext-module.sh kernel/test/auxbus out/kernel/$v/test/auxbus $v W=1 C=1"
    if WERROR=1 KMI_STRICT=1 bash "$K/build-ext-module.sh" "$K/test/auxbus" "$OUT_DIR/kernel/$v/test/auxbus" "$v" W=1 C=1; then
      echo "### [$v] RESULT auxbus: PASS"
    else
      echo "### [$v] RESULT auxbus: FAIL"; fail=1
    fi
  done
  # Negative control for the auxiliary-bus fail-fast: a fake /kbuild whose base object tree is the
  # real one minus CONFIG_AUXILIARY_BUS and the four auxiliary exports (only the files that the
  # container side reads before it would start make). KMI_STRICT=1 must stop before compiling.
  fake=$OUT_DIR/kernel/test/fake-kbuild
  rm -rf "$fake"; mkdir -p "$fake/out-base/include/config"
  drun -v psl-stageb-kbuild:/kbuild:ro -- sh -c '
    set -e; f=/stageb/out/kernel/test/fake-kbuild/out-base
    cp /kbuild/out-base/.stageb-stamp "$f/.stageb-stamp"
    cp /kbuild/out-base/include/config/kernel.release "$f/include/config/kernel.release"
    grep -v "^CONFIG_AUXILIARY_BUS=" /kbuild/out-base/.config > "$f/.config"
    grep -vE "	(auxiliary_device_init|__auxiliary_device_add|__auxiliary_driver_register|auxiliary_driver_unregister)	" /kbuild/out-base/Module.symvers > "$f/Module.symvers"'
  echo "### [base] aux fail-fast: KMI_STRICT=1 against a tree without the auxiliary bus (must fail before make)"
  if drun -v "$fake:/kbuild:ro" -e KMI_STRICT=1 -- /stageb/kernel/build-ext-module.sh --in-container \
       /stageb/kernel/test/auxbus /stageb/out/kernel/test/auxneg base; then
    echo "### [base] RESULT aux fail-fast: FAIL (was not rejected)"; fail=1
  else
    echo "### [base] RESULT aux fail-fast: PASS (rejected as expected)"
  fi
  rm -rf "$fake" "$OUT_DIR/kernel/test/auxneg"
  echo "### EXTMOD-CHECK $([ "$fail" = 0 ] && echo PASS || echo FAIL)"
} > "$LOG" 2>&1
grep -E '^### (\[|EXTMOD)' "$LOG" >&2
[ "$fail" = 0 ]
