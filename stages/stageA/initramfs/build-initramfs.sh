#!/usr/bin/env bash
# A2：构建 PSL initramfs。
# 产物:
#   out/initramfs/psl-initramfs.cpio.lz4   纯 PSL（busybox + psl-tool + /init），不含任何原厂文件
#   out/local-only/init_boot.psl.img       原厂 init_boot ramdisk + PSL（/init → /init.android），仅本地验证打包
# 用法: initramfs/build-initramfs.sh [--no-stock]
# 后端（env.sh）：默认 Builder VM（Debian 快照的 chroot），PSL_BUILD_BACKEND=docker 用 debian 容器
source "$(dirname "$0")/../env.sh"
EXTRA=()
if [ "${1:-}" != "--no-stock" ] && [ -f "$PSL_BOOT_DIR/init_boot/ramdisk" ]; then
  EXTRA=(-v "$PSL_BOOT_DIR/init_boot:/stock:ro")
fi
if [ "$PSL_BUILD_BACKEND" = builder ]; then
  # Builder VM（builder/job.sh initramfs）：同一个 build.sh，在按 initramfs.conf 的 Debian 快照 debootstrap 出来的
  # chroot 里运行（相当于 debian:bookworm 容器）。原厂输入（仅本地）的链接目标在 WORK 外面，虚拟机看不到：
  # 先复制到 WORK 下的暂存目录，用完删掉（不进仓库，也不离开这台机器）
  STK=$CACHE_DIR/.builder-stock; rm -rf "$STK"; JA=()
  if [ ${#EXTRA[@]} -gt 0 ]; then
    mkdir -p "$STK/init_boot" "$STK/tools"
    cp -pR "$PSL_BOOT_DIR/init_boot/." "$STK/init_boot/"
    for d in mkbootimg avb; do cp -pR "$PSL_TOOLS/$d" "$STK/tools/"; done
    JA=(stock)
  fi
  vjob --collect "$(wrel "$OUT_DIR")" --name stagea-initramfs initramfs ${JA[@]+"${JA[@]}"} && rc=0 || rc=$?
  rm -rf "$STK"
  [ $rc = 0 ] || die "Builder VM 里构建 initramfs 失败"
else
"${DOCKER[@]}" run --rm --platform "$DOCKER_PLATFORM" -v "$STAGEA_DIR/initramfs:/src:ro" -v "$PSL_TOOLS:/tools:ro" \
  -v "$OUT_DIR:/out" ${EXTRA[@]+"${EXTRA[@]}"} "$DEBIAN_IMAGE" /src/in-container/build.sh
fi
cat "$OUT_DIR/initramfs/SHA256SUMS"
# 没有原厂输入时没有 local-only：不能让 [ -f ] 的结果成了脚本的退出码（M5.9 干净检出里发现）
if [ -f "$OUT_DIR/local-only/SHA256SUMS" ]; then cat "$OUT_DIR/local-only/SHA256SUMS"; fi
