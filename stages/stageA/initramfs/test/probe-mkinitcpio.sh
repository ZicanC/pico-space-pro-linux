#!/usr/bin/env bash
# 量出“阶段 A 能否直接用 mkinitcpio（SteamOS 的做法）”的事实依据，结果写 logs/mkinitcpio-probe.log。
# 会从镜像站下载 mkinitcpio、mkinitcpio-busybox（版本取自锁定的同步数据库）到一个临时容器里；不改任何产物。
source "$(dirname "$0")/../../env.sh"
HOST_IMG=$("$STAGEA_DIR/rootfs/fetch-bootstrap.sh" 2>/dev/null | tail -1)
"${DOCKER[@]}" run --rm --privileged --platform "$DOCKER_PLATFORM" -v "$STAGEA_DIR/initramfs/test:/h/src:ro" \
  -v "$OUT_DIR/rootfs:/h/rootfs:ro" -v "$CACHE_DIR/rootfs-lock-db:/h/lockdb:ro" \
  -v "$PSL_BOOT_DIR/init_boot/ramdisk:/h/stock-init-boot-ramdisk:ro" \
  "$HOST_IMG" /h/src/in-container/mkinitcpio-probe.sh 2>&1 | grep -v '^warning: database' | tee "$LOG_DIR/mkinitcpio-probe.log"
