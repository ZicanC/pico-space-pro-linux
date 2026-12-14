#!/bin/bash
# 在 debian 容器里运行：校验源码签名，按 gki-like.fragment 配置并编译 Image + 模块。
# Builder VM（M5.8）里由 ../builder/job.sh 在同样的挂载点（/src /cache /build /out）下运行，PSL_IN_BUILDER=1：
# 用虚拟机自己的工具链（Arch Linux ARM 的 GCC），不装包。
set -euo pipefail
V=$1; VARIANT=${2:-}; SRC=/cache/kernel; W=/build; O=/out
if [ "${PSL_IN_BUILDER:-0}" != 1 ]; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq >/dev/null
  apt-get install -y -qq build-essential bc bison flex libssl-dev libelf-dev xz-utils gnupg dirmngr ca-certificates cpio kmod python3 >/dev/null
fi
export GNUPGHOME=$(mktemp -d)
# Greg Kroah-Hartman（稳定版发布签名）
FPR=647F28654894E3BD457199BE38DBBDC86092693E
gpg -q --auto-key-locate clear,wkd --locate-keys gregkh@kernel.org >/dev/null 2>&1 || gpg -q --keyserver hkps://keyserver.ubuntu.com --recv-keys $FPR
xz -dc $SRC/linux-$V.tar.xz | gpg --status-fd 1 --verify $SRC/linux-$V.tar.sign - 2>/dev/null > /tmp/st || true
grep -q "VALIDSIG $FPR" /tmp/st || { cat /tmp/st; echo "内核源码签名校验失败"; exit 1; }
echo "源码签名 OK（$FPR）"
mkdir -p $W; cd $W
[ -d linux-$V ] || tar xf $SRC/linux-$V.tar.xz
KO=.
if [ -n "$VARIANT" ]; then
  # 诊断变体：kbuild 的 O= 要求源码树是干净的，而基础内核是在 linux-$V 里原地编译的，所以另解一份干净源码
  [ -d linux-$V-clean ] || { mkdir -p clean-tmp && tar xf $SRC/linux-$V.tar.xz -C clean-tmp && mv clean-tmp/linux-$V linux-$V-clean && rmdir clean-tmp; }
  cd linux-$V-clean; KO=$W/out-$VARIANT; mkdir -p $KO
else
  cd linux-$V
fi
make -s ARCH=arm64 O=$KO defconfig
# 关掉所有 SoC 平台（只保留 QEMU virt 需要的通用驱动）
sed -i -E 's/^(CONFIG_ARCH_(ACTIONS|AIROHA|SUNXI|ALPINE|APPLE|BCM[A-Z0-9_]*|BERLIN|BITMAIN|EXYNOS|SPARX5|K3|LG1K|HISI|KEEMBAY|MEDIATEK|MESON|MVEBU|NXP|LAYERSCAPE|MXC|S32|MA35|NPCM|QCOM|REALTEK|RENESAS|ROCKCHIP|SEATTLE|INTEL_SOCFPGA|STM32|SYNQUACER|TEGRA|SPRD|THUNDER|THUNDER2|UNIPHIER|VEXPRESS|VISCONTI|XGENE|ZYNQMP|SOPHGO|CIX|BLAIZE|NPCM|MXC|EXYNOS|TESLA_FSD|PENSANDO|AXIADO|R9A[A-Z0-9_]*))=y/# \1 is not set/' $KO/.config
FRAGS=/src/gki-like.fragment; [ -n "$VARIANT" ] && FRAGS="$FRAGS /src/variants/$VARIANT.fragment"
./scripts/kconfig/merge_config.sh -m -O $KO $KO/.config $FRAGS >/dev/null
make -s ARCH=arm64 O=$KO olddefconfig
if [ -z "$VARIANT" ]; then
# 核对关键选项确实生效
for o in HWMON DEVTMPFS FHANDLE USER_NS PID_NS UEVENT_HELPER CRYPTO_USER_API_HASH CRYPTO_USER_API_SKCIPHER KEY_DH_OPERATIONS NF_TABLES SYSVIPC POSIX_MQUEUE CGROUP_PIDS DM_ZERO BTRFS_FS AUTOFS_FS VT; do
  grep -q "^# CONFIG_$o is not set" $KO/.config || { echo "CONFIG_$o 未被关闭（应与原厂一致）"; exit 1; }; done
for o in VIRTIO_BLK VLAN_8021Q DUMMY USB_DUMMY_HCD; do grep -q "^CONFIG_$o=m" $KO/.config || { echo "CONFIG_$o 不是 m"; exit 1; }; done
for o in STATIC_USERMODEHELPER PANIC_ON_OOPS EROFS_FS_ZIP USB_CONFIGFS_NCM USB_CONFIGFS_ACM IP_NF_IPTABLES PSTORE_PMSG SECURITY_SELINUX NULL_TTY PSI BINFMT_MISC; do
  grep -q "^CONFIG_$o=y" $KO/.config || { echo "CONFIG_$o 不是 y（应与原厂一致）"; exit 1; }; done
fi
# KBUILD_BUILD_VERSION: the "#N" in the version string otherwise comes from .version in the persistent build tree and
# goes up on every relink, so the same inputs gave a different Image on each run
export KBUILD_BUILD_TIMESTAMP="2025-11-20" KBUILD_BUILD_USER=psl KBUILD_BUILD_HOST=psl KBUILD_BUILD_VERSION=1
if [ -n "$VARIANT" ]; then
  make -s ARCH=arm64 O=$KO -j$(nproc) Image
  cp $KO/arch/arm64/boot/Image $O/Image; cp $KO/.config $O/config
  echo "完成: 变体 $VARIANT"; exit 0
fi
make -s ARCH=arm64 -j$(nproc) Image modules
rm -rf $O/mods; make -s ARCH=arm64 INSTALL_MOD_PATH=$O/mods modules_install
cp arch/arm64/boot/Image $O/Image; cp .config $O/config
make -s kernelrelease > $O/kernelrelease
sha256sum $O/Image > $O/SHA256SUMS
[ "${PSL_IN_BUILDER:-0}" != 1 ] || { gcc --version | head -n1; ld --version | head -n1; } > $O/toolchain.txt
echo "完成: $(cat $O/kernelrelease)"
