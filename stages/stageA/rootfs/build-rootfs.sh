#!/usr/bin/env bash
# A3：构建 Arch Linux ARM aarch64 rootfs（ext4 镜像 + 校验和 + 包版本清单）。
# 用法:
#   rootfs/build-rootfs.sh --relock     # 刷新同步数据库，解析依赖，下载包，写 packages.lock（所有包升到镜像站当前的版本）
#   rootfs/build-rootfs.sh --relock-keep  # 不刷新数据库：用已锁定的数据库重新解析 packages.txt（加包时用，已有的包版本不变）
#   rootfs/build-rootfs.sh              # 按 packages.lock 精确重建（默认）
# 环境变量:
#   PSL_WITH_STOCK_MODULES=1  把原厂 vendor_dlkm/system_dlkm 模块放进镜像（产物含专有文件，只能本地用）
#   PSL_DEV_AUTOLOGIN=0       去掉串口 root 自动登录
#   rootfs/authorized_keys.local 存在时装进默认用户的 ~/.ssh/authorized_keys（该文件不入库）
source "$(dirname "$0")/../env.sh"
MODE=build; [ "${1:-}" = "--relock" ] && MODE=relock; [ "${1:-}" = "--relock-keep" ] && MODE=relock-keep
HOST_IMG=$("$STAGEA_DIR/rootfs/fetch-bootstrap.sh" | tail -1)
log "宿主镜像: $HOST_IMG"

OUT="$OUT_DIR/rootfs"; mkdir -p "$OUT"
EXTRA=()
if [ "${PSL_WITH_STOCK_MODULES:-0}" = 1 ]; then
  strings "$PSL_BOOT_DIR/boot/kernel" | sed -n 's/^Linux version \([^ ]*\).*/\1/p' | head -1 > "$STAGEA_DIR/rootfs/.kver"
  EXTRA+=(-v "$PSL_FS_DIR:/stock:ro" -e PSL_WITH_STOCK_MODULES=1)
fi
# 本地包（local-packages.txt）：按路径从 work/ 下取，核对 sha256，放到缓存里给容器用
if [ "$MODE" = build ]; then
  rm -rf "$CACHE_DIR/localpkg"; mkdir -p "$CACHE_DIR/localpkg"
  while read -r name sum path; do
    case "$name" in ""|"#"*) continue;; esac
    [ -f "$PSL_WORK/$path" ] || die "本地包 $name 不存在：$PSL_WORK/$path（先在对应目录里构建）"
    [ "$(sha256_of "$PSL_WORK/$path")" = "$sum" ] || die "本地包 $name 的 sha256 与 rootfs/local-packages.txt 不符：$PSL_WORK/$path"
    cp "$PSL_WORK/$path" "$CACHE_DIR/localpkg/"
  done < "$STAGEA_DIR/rootfs/local-packages.txt"
fi
"${DOCKER[@]}" run --rm --privileged --platform "$DOCKER_PLATFORM" \
  -v "$STAGEA_DIR/rootfs:/src:ro" -v "$CACHE_DIR:/cache" -v "$OUT:/out" \
  -e PSL_DEV_AUTOLOGIN="${PSL_DEV_AUTOLOGIN:-1}" ${EXTRA[@]+"${EXTRA[@]}"} \
  "$HOST_IMG" /src/in-container/mkrootfs.sh "$MODE"
if [ "$MODE" != build ]; then mv "$OUT/packages.lock" "$STAGEA_DIR/rootfs/packages.lock"; log "已更新 rootfs/packages.lock"; fi
if [ "$MODE" = build ]; then
  # 镜像设成只读（容器里 publish 已经 chmod 过，但 Docker Desktop 的文件共享不一定把权限位带到宿主）：
  # 要改镜像的人必须先复制一份，发布出去的文件不会被原地改写
  chmod 444 "$OUT"/psl-rootfs-aarch64.ext4 "$OUT"/psl-rootfs-aarch64.erofs
  cat "$OUT/SHA256SUMS"; cat "$OUT/build-info.txt"
fi
