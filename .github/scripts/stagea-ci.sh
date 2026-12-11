#!/usr/bin/env bash
# stages/stageA 里不需要原厂固件、也不需要本地缓存的检查。CI 和本地复现用同一个脚本（在仓库根目录运行）：
#
#   .github/scripts/stagea-ci.sh initramfs    在 debian:bookworm 容器里跑 initramfs/in-container/build.sh --no-stock 的那部分：
#                                             静态编译 psl-tool（-Werror）并跑它的 SHA-256 自检、busybox ash 单元测试、
#                                             钩子语法 / 静态链接 / 目录结构守卫，组装 cpio。
#                                             在 arm64 上还把产物的 SHA-256 和 logs/initramfs-build.log 里记录的比较（可复现性）。
#
# 不做的：rootfs 构建（build-rootfs.sh）要 stageA/cache/rootfs-lock-db 里锁定时的同步数据库，它不在仓库里，
# 干净检出没法按 packages.lock 重建；psl-tool-test.sh 和 QEMU 场景依赖 rootfs 与测试内核。见 docs/ci.md。
set -euo pipefail
ROOT=$(pwd -P)
SA=$ROOT/stages/stageA
[ -f "$SA/env.sh" ] || { echo "在仓库根目录运行" >&2; exit 2; }
OUT=${PSL_CI_BUILD:-$ROOT/.ci-build}/stagea-initramfs

case "${1:-}" in
  initramfs)
    rm -rf "$OUT"; mkdir -p "$OUT"
    # 不挂 /stock、/tools：build.sh 只在有原厂 ramdisk 时才用它们
    docker run --rm -v "$SA/initramfs:/src:ro" -v "$OUT:/out" debian:bookworm /src/in-container/build.sh 2>&1 \
      | tee "$OUT.log"
    rc=${PIPESTATUS[0]}
    [ "$rc" = 0 ] || exit "$rc"
    grep -E '^== ash 单元测试|PASS=|FAIL=' "$OUT.log" | tail -n 3 || true
    cat "$OUT/initramfs/SHA256SUMS" "$OUT/initramfs/build-info.txt"
    if [ -f "$OUT/local-only/SHA256SUMS" ]; then echo "不该生成 local-only 产物" >&2; exit 1; fi
    arch=$(docker run --rm debian:bookworm uname -m)
    want=$(sed -n 's/^\([0-9a-f]\{64\}\)  psl-initramfs.cpio.lz4$/\1/p' "$SA/logs/initramfs-build.log" | tail -n 1)
    got=$(sed -n 's/^\([0-9a-f]\{64\}\)  psl-initramfs.cpio.lz4$/\1/p' "$OUT/initramfs/SHA256SUMS")
    if [ "$arch" != aarch64 ]; then
      echo "容器架构 $arch：产物不是 aarch64，跳过与记录哈希的比较"
    elif [ -z "$want" ]; then
      echo "logs/initramfs-build.log 里没有记录的哈希，跳过比较"
    elif [ "$want" = "$got" ]; then
      echo "可复现：psl-initramfs.cpio.lz4 与 logs/initramfs-build.log 记录的 $want 逐字节相同"
    else
      msg="psl-initramfs.cpio.lz4 的 SHA-256 是 $got，logs/initramfs-build.log 记录的是 $want（改了 initramfs 却没更新构建日志，或构建不可复现）"
      if [ "${GITHUB_ACTIONS:-}" = true ]; then echo "::warning::$msg"; else echo "警告：$msg"; fi
    fi
    ;;
  *) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
