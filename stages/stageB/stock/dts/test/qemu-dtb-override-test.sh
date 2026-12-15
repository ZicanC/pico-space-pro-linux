#!/bin/bash
# Experiment: which parts of a user-supplied -dtb does QEMU's virt machine rewrite?
#   usage: qemu-dtb-override-test.sh [debian|pinned]
#   debian (default): qemu-system-aarch64 of psl-stageb-base  -> logs/p0-dt-qemu-override.log
#   pinned: QEMU build in docker volume psl-stageb-qemu       -> logs/p0-dt-qemu-override-pinned.log
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../../env.sh"
stageb_docker_gate   # 原厂 DT 的研究，没有不用 Docker 的版本（drun 在管道里：开头就拦）
case "${1:-debian}" in
  debian) drun -e PYTHONDONTWRITEBYTECODE=1 -- bash /stageb/stock/dts/test/in-container/override-test.sh 2>&1 |
            tee "$LOG_DIR/p0-dt-qemu-override.log";;
  pinned) drun -v psl-stageb-qemu:/qemu-build:ro -e PYTHONDONTWRITEBYTECODE=1 \
            -e QEMU_BIN=/qemu-build/install/bin/qemu-system-aarch64 -e OUT_SUFFIX=-pinned -- \
            bash /stageb/stock/dts/test/in-container/override-test.sh 2>&1 |
            tee "$LOG_DIR/p0-dt-qemu-override-pinned.log";;
  *) die "usage: $0 [debian|pinned]";;
esac
