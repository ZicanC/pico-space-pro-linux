#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# abi-check.sh - struct/union/enum/typedef layout check of out-of-tree modules against the BTF
# embedded in the stock Image.
#
#   abi-check.sh [KO ...]
#
# Principle: a module only has to agree with the running kernel on the types it actually
# touches.  For each KO (built with debug info by build-ext-module.sh) the DWARF of the module
# is converted to BTF (pahole -J) - that is exactly the set of types the module's code was
# compiled against - and every named type in it is compared with the stock BTF
# (tools/btf_diff.py: size, member names, offsets, bitfields, member types).
#
# Without arguments: the ABI probe (abi-probe/: never loaded; it includes the headers of every
# API family our stubs and drivers use and keeps all their types with
# -fno-eliminate-unused-debug-types) plus every .ko below out/modbuild/{test,stubs}.
# Log: logs/p0-modbuild-abi-check.log; per-module reports: out/modbuild/abi-check/*.report
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ ! -e /.dockerenv ]; then
  # shellcheck source=../../env.sh
  source "$HERE/../../env.sh"
  stageb_docker_gate          # 原厂模块的 ABI 研究，没有不用 Docker 的版本（drun 在管道里：开头就拦）
  L=$LOG_DIR/p0-modbuild-abi-check.log
  kos=()
  if [ $# -eq 0 ]; then
    "$HERE/build-ext-module.sh" --no-check "$HERE/abi-probe" "$OUT_DIR/modbuild/abi-probe" > /dev/null
    kos+=("/stageb/out/modbuild/abi-probe/psl_abi_probe.ko")
    while IFS= read -r k; do kos+=("/stageb/${k#"$STAGEB_DIR"/}"); done \
      < <(find "$OUT_DIR/modbuild/test" "$OUT_DIR/modbuild/stubs" -name '*.ko' | sort)
  else
    for k in "$@"; do
      a="$(cd "$(dirname "$k")" && pwd)/$(basename "$k")"
      case "$a" in "$STAGEB_DIR"/*) kos+=("/stageb/${a#"$STAGEB_DIR"/}") ;; *) die "not below $STAGEB_DIR: $k" ;; esac
    done
  fi
  drun --name "psl-stageb-abicheck-$$" -- /stageb/stock/modbuild/abi-check.sh "${kos[@]}" 2>&1 | tee "$L"
  exit "${PIPESTATUS[0]}"
fi

rc=0
R=/stageb/out/modbuild/abi-check
mkdir -p "$R"
echo "# abi-check.sh $(date -u +%FT%TZ); stock BTF: /stageb/out/modbuild/stock-vmlinux.btf; $(pahole --version)"
for ko in "$@"; do
  echo "== $ko"
  btf=/tmp/$(basename "$ko" .ko).btf
  pahole -J --btf_encode_detached="$btf" "$ko" 2> /tmp/pahole.err || { cat /tmp/pahole.err; rc=1; continue; }
  set +e
  python3 -I /stageb/stock/modbuild/tools/btf_diff.py /stageb/out/modbuild/stock-vmlinux.btf "$btf" \
    --strict --report "$R/$(basename "$ko" .ko).report" | sed 's/^/  /'
  r=${PIPESTATUS[0]}
  set -e
  echo "  full report: out/modbuild/abi-check/$(basename "$ko" .ko).report"
  [ "$r" -eq 0 ] || rc=1
done
echo "RESULT: $([ $rc -eq 0 ] && echo OK || echo DIFFERENCES) (exit $rc)"
exit $rc
