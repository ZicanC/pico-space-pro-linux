#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# Run every stock-boot experiment (01..08) in order.  Each one keeps its own
# logs/p0-stock-boot-*.log; the console output of this run goes to
# logs/p0-stock-boot-run-all.log.  About 5-8 minutes under TCG.
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

for s in 01-boot-matrix.sh 02-gki-virtio.sh 03-vendor-leaf.sh 04-pci-msm-chain.sh 05-copro.sh \
         06-modsig.sh 07-pci.sh 08-mainline.sh; do
  echo "######## $s ($(date -u +%FT%TZ))"
  "$B/$s"
done 2>&1 | tee "$LOG_DIR/p0-stock-boot-run-all.log"
echo "######## done ($(date -u +%FT%TZ))" | tee -a "$LOG_DIR/p0-stock-boot-run-all.log"
