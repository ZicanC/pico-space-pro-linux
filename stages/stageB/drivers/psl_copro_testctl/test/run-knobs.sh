#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# run-knobs.sh CONFIG - checks the difftest step-15 knobs (docs/driver-plan.md 7.2) with the
# same paths on each P3 configuration (static knob_test, see knob_test.c):
#   a       stock kernel + 13 stock copro modules (run-stock.sh default order) + psl_copro_testctl.ko
#   b       mainline kernel + psl stack (B1/B2 interface stubs, mock psl_liteipc, psl_litequeue
#           test_hooks=1, psl_vivian_testctl.ko; lists of drivers/psl_litequeue/test/build-test.sh)
#   c       stock kernel + the same psl stack built for the stock target
# Log: logs/p1-drv-lq-knobs-<CONFIG>.log; PASS needs "KNOB-TEST: PASS" and "knobs: done".
# Needs: drivers/build.sh stock psl_copro_testctl (a), drivers/psl_litequeue/test/build-test.sh (b, c).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../../env.sh
source "$HERE/../../../env.sh"
T="$OUT_DIR/p1-drv-lq/knob"
CFG=${1:?usage: run-knobs.sh a|b|c}
c() { echo "/stageb/${1#"$STAGEB_DIR"/}"; }

mkdir -p "$T/payload/bin"
cp "$HERE/payload/run.sh" "$T/payload/run.sh"
chmod +x "$T/payload/run.sh"
drun -- gcc -static -O2 -Wall -Wextra -Werror -o "$(c "$T/payload/bin/knob_test")" "$(c "$HERE/knob_test.c")"

name="p1-drv-lq-knobs-$CFG"
work="$T/run/$name"
mkdir -p "$work"
case "$CFG" in
  a)
    ko="$OUT_DIR/drivers/stock/psl_copro_testctl/psl_copro_testctl.ko"
    [ -f "$ko" ] || die "build it first: drivers/build.sh stock psl_copro_testctl"
    {
      echo "# stock copro stack (stock/boot/copro-modules.order, stubs substituted) + psl_copro_testctl"
      sed -e "s|^#STUB qcom_ipc_logging .*|/stageb/out/modbuild/stubs/psl_ipc_logging_stub/psl_ipc_logging_stub.ko|" \
          -e "s|^#STUB pci-msm-drv .*|/stageb/out/modbuild/stubs/psl_msm_pcie_stub/psl_msm_pcie_stub.ko|" \
          -e '/^#OPT /d' "$STAGEB_DIR/stock/boot/copro-modules.order" | grep -Ev '^[[:space:]]*(#|$)'
      c "$ko"
    } > "$work/modules.list"
    runner=run-stock.sh append="" ;;
  b|c)
    v=base runner=run-mainline.sh
    [ "$CFG" = c ] && v=stock runner=run-stock.sh
    src="$OUT_DIR/p1-drv-lq/lists/$v-mock.list"
    [ -f "$src" ] || die "missing $src (drivers/psl_litequeue/test/build-test.sh $v)"
    sed 's/@REPLY@/ok/' "$src" > "$work/modules.list"
    append="cma=64M" ;;
  *) die "CONFIG must be a, b or c" ;;
esac
exec bash "$STAGEB_DIR/stock/bringup/$runner" --icount --modules "$work/modules.list" \
  --payload "$T/payload" --workdir "$work" --log "$name" --transcript none \
  ${append:+--append "$append"} --timeout 900 \
  --expect '^KNOB-TEST: PASS' --expect '^knobs: done'
