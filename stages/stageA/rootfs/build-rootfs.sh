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
#   PSL_BUILD_BACKEND=builder（默认，Builder VM）| docker（env.sh）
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
    [ -f "$PSL_WORK/$path" ] || die "本地包 $name 不存在：$PSL_WORK/${path}（先在对应目录里构建）"
    [ "$(sha256_of "$PSL_WORK/$path")" = "$sum" ] || die "本地包 $name 的 sha256 与 rootfs/local-packages.txt 不符：$PSL_WORK/$path"
    cp "$PSL_WORK/$path" "$CACHE_DIR/localpkg/"
  done < "$STAGEA_DIR/rootfs/local-packages.txt"
fi
if [ "$PSL_BUILD_BACKEND" = builder ]; then
  # Builder VM（builder/job.sh rootfs）：同一个 mkrootfs.sh，在同一个引导 tarball 解开的目录里（overlay，相当于容器）运行。
  # 结果先取回到暂存目录（vfetch：APFS 克隆，稀疏镜像保持稀疏），再按 publish.sh 的规则发布到 out/rootfs：内容没变的文件不动（inode、mtime 不变），
  # 变了的先写临时名再 rename（取回会整个替换同名文件，不能直接取回到 out/rootfs）
  [ "${PSL_WITH_STOCK_MODULES:-0}" = 1 ] && die "PSL_WITH_STOCK_MODULES=1 只支持 PSL_BUILD_BACKEND=docker（原厂 fs 目录不在 WORK 里，虚拟机看不到）"
  ST=$OUT_DIR/.builder-rootfs; rm -rf "$ST"
  vjob --name stagea-rootfs rootfs "$MODE" "${PSL_DEV_AUTOLOGIN:-1}" || die "Builder VM 里构建 rootfs 失败"
  vfetch stagea-rootfs "$ST"
  # 虚拟机里补下载的包、relock 刷新的数据库放回 stageA/cache（docker 路径里容器直接写这里）
  mkdir -p "$CACHE_DIR/pkg" "$CACHE_DIR/rootfs-lock-db"
  for f in "$ST"/cache/pkg/*; do [ -e "$f" ] && { [ -e "$CACHE_DIR/pkg/${f##*/}" ] || cp "$f" "$CACHE_DIR/pkg/"; }; done
  if [ -d "$ST/cache/rootfs-lock-db" ]; then rm -f "$CACHE_DIR"/rootfs-lock-db/*.db; cp "$ST"/cache/rootfs-lock-db/*.db "$CACHE_DIR/rootfs-lock-db/"; fi
  if [ "$MODE" = build ]; then
    hpublish() {  # 宿主上的 publish（publish.sh 的同一套规则）：SRC DST MODE
      local src=$1 dst=$2 mode=$3 tmp
      if [ -f "$dst" ] && [ ! -L "$dst" ] && cmp -s "$src" "$dst"; then chmod "$mode" "$dst"; return 0; fi
      tmp="$(dirname "$dst")/.$(basename "$dst").new.$$"; rm -f "$tmp"
      cp -c "$src" "$tmp" 2>/dev/null || cp "$src" "$tmp"
      chmod "$mode" "$tmp"; mv -f "$tmp" "$dst"
    }
    rm -f "$OUT"/.*.new.*
    for f in psl-rootfs-aarch64.ext4 psl-rootfs-aarch64.erofs; do hpublish "$ST/rootfs/$f" "$OUT/$f" 444; done
    for f in tree.list tree.sha256 packages.manifest packages.explicit rootfs.du e2fsck.log fsck-erofs.log verity.info \
             build-info.txt builder-toolchain.txt SHA256SUMS; do hpublish "$ST/rootfs/$f" "$OUT/$f" 644; done
  else
    mv "$ST/rootfs/packages.lock" "$OUT/packages.lock"
  fi
  rm -rf "$ST"
else
"${DOCKER[@]}" run --rm --privileged --platform "$DOCKER_PLATFORM" \
  -v "$STAGEA_DIR/rootfs:/src:ro" -v "$CACHE_DIR:/cache" -v "$OUT:/out" \
  -e PSL_DEV_AUTOLOGIN="${PSL_DEV_AUTOLOGIN:-1}" ${EXTRA[@]+"${EXTRA[@]}"} \
  "$HOST_IMG" /src/in-container/mkrootfs.sh "$MODE"
fi
if [ "$MODE" != build ]; then mv "$OUT/packages.lock" "$STAGEA_DIR/rootfs/packages.lock"; log "已更新 rootfs/packages.lock"; fi
if [ "$MODE" = build ]; then
  # 镜像设成只读（容器里 publish 已经 chmod 过，但 Docker Desktop 的文件共享不一定把权限位带到宿主）：
  # 要改镜像的人必须先复制一份，发布出去的文件不会被原地改写
  chmod 444 "$OUT"/psl-rootfs-aarch64.ext4 "$OUT"/psl-rootfs-aarch64.erofs
  cat "$OUT/SHA256SUMS"; cat "$OUT/build-info.txt"
fi
