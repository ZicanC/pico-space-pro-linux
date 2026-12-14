#!/bin/bash
# M5.10 Venus 第二轮：给 Vivian 取帧点用的客体内核 = 阶段 B 的 emu 或 emu-hmd 变体（同一份 .config、同一个
# Kconfig.stageb、同样的 clang 23；emu-hmd 另有阶段 B 拷来的合成器内核补丁）+ patches/linux-6.12.58-000{1,2}-*.patch
# （blob 对齐、部分映射的回移）。参数：变体 emu（默认，窗口路径）或 emu-hmd（租约路径）。
# 只换 Image：virtio-gpu 是内建的（CONFIG_DRM_VIRTIO_GPU=y），两个补丁不改导出符号，所以阶段 B 导出的模块树
# （stageb-qemu/out/export/emu/lib/modules/6.12.58-stageb-emu，含 Vivian 驱动）原样沿用。作业里比较 Module.symvers：
# 和阶段 B 的逐行相同才算可以沿用，否则失败。
# 在 Builder VM 里运行（WORK 只读，结果写 $PSL_OUT）：
#   tools/workspace.py psl builder job --start --cpus 4 --mem 4096 --collect gpu/venus/kernel-emu simulator/gpu/venus/kernel-emu-job.sh
#   tools/workspace.py psl builder job --start --cpus 4 --mem 4096 --name kernel-emu-hmd --collect gpu/venus/kernel-emu-hmd \
#       simulator/gpu/venus/kernel-emu-job.sh emu-hmd
# 之后在宿主上：simulator/gpu/venus/kernel-export.py emu|emu-hmd（补齐与阶段 B 导出目录同义的 SHA256SUMS 等，证据记录读它们）
# psl build system 的 venus-kernel-emu / venus-kernel-hmd 两步经 kernel-build.py 做这三件事，输入没变就跳过。
# 成功后删掉缓存盘上的构建树（下次反正从头解包，ccache 留着）；失败时留下，查完用
#   ... psl builder job --start simulator/gpu/venus/kernel-emu-job.sh --clean
set -euo pipefail
: "${PSL_OUT:?由 psl builder job 运行}"
S=${PSL_SRC:-/psl/src}
V=6.12.58
VARIANT=${1:-emu}
case "$VARIANT" in
  emu) EMU=$S/stageb-qemu/out/b10k/kernel/emu; EXTRA_PATCHES= ;;          # 阶段 B 的构建记录：config、Kconfig.stageb、Module.symvers
  emu-hmd) EMU=$S/stageb-qemu/out/b11/kernel/emu-hmd; EXTRA_PATCHES=$S/stageb-qemu/out/b11/kdir/patches ;;
  --clean) ;;
  *) echo "变体是 emu 或 emu-hmd" >&2; exit 1 ;;
esac
KB=/var/cache/psl/build/venus-kbuild-$VARIANT
if [ "${1:-}" = --clean ]; then
  rm -rf /var/cache/psl/build/venus-kbuild-emu /var/cache/psl/build/venus-kbuild-emu-hmd
  sudo -n fstrim /var/cache/psl >/dev/null 2>&1 || true; echo "removed $KB"; exit 0
fi
for f in config Kconfig.stageb Module.symvers kernelrelease; do
  [ -f "$EMU/$f" ] || { echo "没有 $EMU/$f（先构建阶段 B 的 emu 变体）" >&2; exit 1; }
done
REL=$V-stageb-$VARIANT
[ "$(cat "$EMU/kernelrelease")" = "$REL" ] || { echo "阶段 B 的 $VARIANT 变体不是 $REL" >&2; exit 1; }
trap 'sudo -n fstrim /var/cache/psl >/dev/null 2>&1 || true' EXIT
rm -rf "$KB"; mkdir -p "$KB"; cd "$KB"
tar xf "$S/stageA/cache/kernel/linux-$V.tar.xz"
cd "linux-$V"
for p in ${EXTRA_PATCHES:+"$EXTRA_PATCHES"/*.patch} "$S"/simulator/gpu/venus/patches/linux-$V-*.patch; do
  echo "patch $(basename "$p")"
  patch -p1 --no-backup-if-mismatch < "$p"
done
cp "$EMU/Kconfig.stageb" Kconfig.stageb
cp "$EMU/config" .config
mk() { make -s ARCH=arm64 LLVM=1 KBUILD_KCONFIG=Kconfig.stageb "$@"; }
mk olddefconfig
diff <(grep -E '^CONFIG' "$EMU/config" | sort) <(grep -E '^CONFIG' .config | sort) > "$PSL_OUT/config-diff.txt" || {
  echo "配置和阶段 B 的 emu 变体不同：" >&2; cat "$PSL_OUT/config-diff.txt" >&2; exit 1; }
[ "$(mk kernelrelease)" = "$REL" ] || { echo "kernelrelease 不是 $REL" >&2; exit 1; }
export KBUILD_BUILD_TIMESTAMP="2025-11-20" KBUILD_BUILD_USER=psl KBUILD_BUILD_HOST=psl
cc=clang; command -v ccache >/dev/null && cc="ccache clang"
mk CC="$cc" -j"$(nproc)" Image modules
# 模块树能否沿用：导出符号及其 CRC 必须和阶段 B 的一致
if ! diff <(sort "$EMU/Module.symvers") <(sort Module.symvers) > "$PSL_OUT/symvers-diff.txt"; then
  echo "Module.symvers 和阶段 B 的不同（$(wc -l < "$PSL_OUT/symvers-diff.txt") 行），不能沿用阶段 B 的模块树" >&2; exit 1
fi
cp arch/arm64/boot/Image "$PSL_OUT/Image"
cp .config "$PSL_OUT/config"
mk kernelrelease > "$PSL_OUT/kernelrelease"
{ echo "base: stage B $VARIANT variant ($(sha256sum "$EMU/config" | cut -d' ' -f1)  ${EMU#$S/}/config)"
  [ -n "$EXTRA_PATCHES" ] && for p in "$EXTRA_PATCHES"/*.patch; do echo "  stage B patch $(sha256sum "$p" | cut -d' ' -f1)  ${p#$S/}"; done
  echo "builder_kernel=$(uname -r)"; clang --version | head -n1; ld.lld --version | head -n1
  echo "Module.symvers identical to stage B $VARIANT: yes"
  echo "Module.symvers sha256: $(sha256sum Module.symvers | cut -d' ' -f1)"
  echo "patches:"; for p in "$S"/simulator/gpu/venus/patches/linux-$V-*.patch; do
    echo "  $(sha256sum "$p" | cut -d' ' -f1)  ${p#$S/}"; done; } > "$PSL_OUT/build-info.txt"
# SHA256SUMS、EXPORT-INFO.txt、config-<release>、modules*.list（与阶段 B 导出目录同义）由宿主上的 kernel-export.py 写
(cd "$PSL_OUT" && rm -f SHA256SUMS EXPORT-INFO.txt && sha256sum Image > Image.sha256)
cat "$PSL_OUT/build-info.txt" "$PSL_OUT/Image.sha256"
cd / && rm -rf "$KB"
