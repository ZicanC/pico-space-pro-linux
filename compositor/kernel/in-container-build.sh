#!/bin/bash
# 容器里：主线 6.12.58 + stageA 的 gki-like.fragment + compositor.fragment + patches/ → /out/Image
#   /src   = compositor/kernel（只读）  /stagea = stageA/kernel-test（只读）  /tar = stageA/cache/kernel（只读）
#   /build = 构建卷                      /out    = compositor/out/kernel
set -euo pipefail
V=6.12.58; SHA=5f1c4c546660a6a81046fdfa6195306bad2c8d17c0d69876dc100a85ad4613ac; J=${JOBS:-3}
echo "$SHA  /tar/linux-$V.tar.xz" | sha256sum -c -
cd /build
[ -d linux-$V ] || tar xf /tar/linux-$V.tar.xz
cd linux-$V
# 补丁：先还原再打（幂等）
for p in /src/patches/*.patch; do
  for f in $(grep '^+++ b/' "$p" | sed 's|^+++ b/||'); do [ -f "$f.psl-orig" ] && cp "$f.psl-orig" "$f" || cp "$f" "$f.psl-orig"; done
  patch -p1 --no-backup-if-mismatch < "$p"
done
make -s ARCH=arm64 defconfig
# 与 stageA/kernel-test/in-container-build.sh 相同：关掉所有 SoC 平台
sed -i -E 's/^(CONFIG_ARCH_(ACTIONS|AIROHA|SUNXI|ALPINE|APPLE|BCM[A-Z0-9_]*|BERLIN|BITMAIN|EXYNOS|SPARX5|K3|LG1K|HISI|KEEMBAY|MEDIATEK|MESON|MVEBU|NXP|LAYERSCAPE|MXC|S32|MA35|NPCM|QCOM|REALTEK|RENESAS|ROCKCHIP|SEATTLE|INTEL_SOCFPGA|STM32|SYNQUACER|TEGRA|SPRD|THUNDER|THUNDER2|UNIPHIER|VEXPRESS|VISCONTI|XGENE|ZYNQMP|SOPHGO|CIX|BLAIZE|TESLA_FSD|PENSANDO|AXIADO|R9A[A-Z0-9_]*))=y/# \1 is not set/' .config
# gki-like 里显式关了 DRM（"裁剪，加快编译"），本片段在它之后合并，后者优先
./scripts/kconfig/merge_config.sh -m .config /stagea/gki-like.fragment /src/compositor.fragment >/dev/null
make -s ARCH=arm64 olddefconfig
for o in DEVTMPFS FHANDLE USER_NS PID_NS UEVENT_HELPER VT AUTOFS_FS SYSVIPC DRM_FBDEV_EMULATION; do
  grep -q "^# CONFIG_$o is not set" .config || { echo "CONFIG_$o 未被关闭（应与原厂一致）"; exit 1; }; done
for o in DRM DRM_VIRTIO_GPU VIRTIO_INPUT VIRTIO_BLK INPUT_EVDEV STATIC_USERMODEHELPER 9P_FS ZRAM; do
  grep -q "^CONFIG_$o=y" .config || { echo "CONFIG_$o 不是 y"; exit 1; }; done
# KBUILD_BUILD_VERSION: the "#N" in the version string otherwise comes from .version in the persistent build tree and
# goes up on every relink, so the same inputs gave a different Image on each run
export KBUILD_BUILD_TIMESTAMP="2025-11-20" KBUILD_BUILD_USER=psl KBUILD_BUILD_HOST=psl KBUILD_BUILD_VERSION=1
make -s ARCH=arm64 -j"$J" Image
cp arch/arm64/boot/Image /out/Image; cp .config /out/config
make -s kernelrelease > /out/kernelrelease
# 与 stageA 测试内核配置的差异：只列取值为 y / m / 数值 / 字符串的选项（新出现的子菜单里一长串 "is not set" 不列）
if [ -f /stageaout/config ]; then
  diff <(grep -E '^CONFIG' /stageaout/config | sort) <(grep -E '^CONFIG' .config | sort) > /out/config-diff-vs-stageA.txt || true
fi
( cd /out && sha256sum Image > SHA256SUMS )
echo "完成: $(cat /out/kernelrelease)  $(sha256sum < /out/Image | cut -c1-16)"
