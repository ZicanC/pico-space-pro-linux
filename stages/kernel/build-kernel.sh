#!/usr/bin/env bash
# 构建一个内核变体（在工具链容器里，源码和构建目录在 docker 卷 psl-kernel-build 里）。
# 用法: build-kernel.sh <变体>
#   baseline  原厂 IKCONFIG + build.fragment          （KMI 比较的基线，不是给人用的）
#   psl       baseline + psl.fragment                  （A1 的内核：不破坏 KMI）
#   full      psl + kmi-break.fragment                 （全部想要的选项；破坏 KMI，原厂模块不能用）
# 输出 out/<变体>/：Image、config、System.map、Module.symvers、modules/、natural-crcs.tsv、symtypes.txt.xz、SHA256SUMS
# OUT_NAME=名字 可以把输出放到 out/<名字>（可复现性检查时第二次构建用）
source "$(dirname "$0")/env.sh"
V=${1:?用法: build-kernel.sh baseline|psl|full}
case "$V" in
baseline) FR=(build);;
psl)      FR=(build psl);;
full)     FR=(build psl kmi-break);;
*) die "未知变体 $V";;
esac
OUT="$OUT_DIR/${OUT_NAME:-$V}"; mkdir -p "$OUT"
[ -s "$STAGEB_ABI/Module.symvers" ] || die "找不到原厂符号 CRC：$STAGEB_ABI/Module.symvers（Stage B 的 setup-ack.sh 生成）"
docker volume create "$BUILD_VOLUME" >/dev/null
docker run --rm --name "psl-kernel-build-${OUT_NAME:-$V}" --cpus 3 --platform "$DOCKER_PLATFORM" -v "$KERNEL_DIR:/k:ro" -v "$BUILD_VOLUME:/kb" -v "$OUT:/out" \
  -v "$STAGEB_ABI:/abi:ro" -e CONFIG_ONLY="${CONFIG_ONLY:-0}" "$BUILD_IMAGE" /k/in-container/build.sh "$V" "${FR[@]}"
