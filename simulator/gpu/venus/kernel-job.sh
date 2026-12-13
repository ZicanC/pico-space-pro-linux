#!/bin/bash
# M5.10 Venus：客体内核变体 = 合成器测试内核（同一份 .config、同样的 compositor/kernel/patches）
#                             + patches/linux-6.12.58-0001-drm-virtio-blob-alignment.patch（VIRTIO_GPU_F_BLOB_ALIGNMENT 回移）
#                             + patches/linux-6.12.58-0002-drm-virtio-partial-maps.patch（上游 7f3b11934f96，部分映射）
# 在 Builder VM 里运行（当前目录 WORK 只读，结果写 $PSL_OUT）：
#   tools/workspace.py psl builder job --start --collect gpu/venus/kernel simulator/gpu/venus/kernel-job.sh
# 构建树在缓存盘 /var/cache/psl/build/venus-kbuild（每次重新解包打补丁；ccache 复用编译结果）。
# 用完清理：... psl builder job --start simulator/gpu/venus/kernel-job.sh --clean
set -euo pipefail
: "${PSL_OUT:?由 psl builder job 运行}"
S=${PSL_SRC:-/psl/src}
V=6.12.58
KB=/var/cache/psl/build/venus-kbuild
if [ "${1:-}" = --clean ]; then   # 用完删构建树（缓存盘是稀疏文件，fstrim 把块还给宿主）
  rm -rf "$KB"; sudo -n fstrim /var/cache/psl >/dev/null 2>&1 || true; echo "removed $KB"; exit 0
fi
CFG=$S/compositor/out/kernel/config
[ -f "$CFG" ] || { echo "没有 $CFG（先构建合成器测试内核）" >&2; exit 1; }
trap 'sudo -n fstrim /var/cache/psl >/dev/null 2>&1 || true' EXIT
rm -rf "$KB"; mkdir -p "$KB"; cd "$KB"
tar xf "$S/stageA/cache/kernel/linux-$V.tar.xz"
cd "linux-$V"
for p in "$S"/compositor/kernel/patches/*.patch "$S"/simulator/gpu/venus/patches/linux-$V-*.patch; do
  echo "patch $(basename "$p")"
  patch -p1 --no-backup-if-mismatch < "$p"
done
cp "$CFG" .config
make -s ARCH=arm64 olddefconfig
# 配置必须和合成器测试内核完全一样（补丁不加新选项）
diff <(grep -E '^CONFIG' "$CFG" | sort) <(grep -E '^CONFIG' .config | sort) > "$PSL_OUT/config-diff.txt" || {
  echo "配置和合成器测试内核不同：" >&2; cat "$PSL_OUT/config-diff.txt" >&2; exit 1; }
export KBUILD_BUILD_TIMESTAMP="2025-11-20" KBUILD_BUILD_USER=psl KBUILD_BUILD_HOST=psl
cc=gcc; command -v ccache >/dev/null && cc="ccache gcc"
make -s ARCH=arm64 CC="$cc" -j"$(nproc)" Image
cp arch/arm64/boot/Image "$PSL_OUT/Image"
cp .config "$PSL_OUT/config"
make -s kernelrelease > "$PSL_OUT/kernelrelease"
{ echo "builder_kernel=$(uname -r)"; gcc --version | head -n1; ld --version | head -n1
  echo "patches:"; for p in "$S"/compositor/kernel/patches/*.patch "$S"/simulator/gpu/venus/patches/linux-$V-*.patch; do
    echo "  $(sha256sum "$p" | cut -d' ' -f1)  ${p#$S/}"; done; } > "$PSL_OUT/build-info.txt"
(cd "$PSL_OUT" && sha256sum Image > SHA256SUMS)
cat "$PSL_OUT/SHA256SUMS"
