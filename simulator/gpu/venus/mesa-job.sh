#!/bin/bash
# M5.10 Venus 第二轮：客体 Venus 驱动 = Mesa 26.3.1（与客体里 ALARM 的 vulkan-virtio 1:26.3.1-3 同一版本）
#                                     + patches/mesa-26.3.1-0001-venus-opaque-fd-renderer-handle.patch
# 只编 Venus（-Dvulkan-drivers=virtio，不编 Gallium、GL、LLVM），产物是一个 libvulkan_virtio.so，
# 客体里由 guest/desktop.sh、guest/run.sh 盖在包里的同名文件上（不重新打包）。
# Builder VM 的 glibc、libdrm、wayland、expat、zstd 与合成器 rootfs 的版本逐项相同（packages.lock 对 packages.manifest）。
# 在 Builder VM 里运行（WORK 只读，结果写 $PSL_OUT）。平常由 mesa-build.py（psl build system 的 venus-guest-mesa 一步）
# 准备好输入再启动，输入没变时不跑：
#   tools/workspace.py psl build system --only venus-guest-mesa      或   python3 simulator/gpu/venus/mesa-build.py
# 输入都按 host.lock 核对，不符就停（宿主上 mesa-build.py 按锁下载、取、做好它们）：
#   WORK/gpu/venus/src/dl/mesa-26.3.1.tar.xz（file 条目的 sha256），WORK/gpu/venus/src/venus-protocol-1.1.3（git 条目的提交），
#   WORK/gpu/venus/pylib（wheel 条目里 mako、markupsafe、pyyaml、packaging 的纯 Python 部分；Builder VM 没有 python-mako；
#   .psl-pylib 记着它由哪些 wheel 做成和文件树摘要，这里重算比对）。
# 同一个作业还打客体包 psl-gpu-venus（pkg/PKGBUILD），顺带编 guest/vkshare-probe.c（gcc，链 Builder VM 的 vulkan-icd-loader）。
# 用完清理：... psl builder job --start simulator/gpu/venus/mesa-job.sh --clean
set -euo pipefail
: "${PSL_OUT:?由 psl builder job 运行}"
S=${PSL_SRC:-/psl/src}
V=26.3.1
B=/var/cache/psl/build/venus-mesa
if [ "${1:-}" = --clean ]; then
  rm -rf "$B"; sudo -n fstrim /var/cache/psl >/dev/null 2>&1 || true; echo "removed $B"; exit 0
fi
die() { echo "mesa-job.sh: $*" >&2; exit 1; }
LOCK=$S/simulator/gpu/venus/host.lock
lockval() { awk -v k="$1" -v n="$2" '$1==k && $2==n {print $3; f=1} END {exit !f}' "$LOCK"; }
MESA_SHA256=$(lockval file "mesa-$V.tar.xz") || die "host.lock 里没有 file mesa-$V.tar.xz"
VENUS_PROTOCOL_COMMIT=$(lockval git venus-protocol) || die "host.lock 里没有 git venus-protocol"   # v1.1.3
TB=$S/gpu/venus/src/dl/mesa-$V.tar.xz
echo "$MESA_SHA256  $TB" | sha256sum -c - || die "$TB 和 host.lock 的 sha256 不符（宿主：python3 simulator/gpu/venus/mesa-build.py）"
# pylib：由 host.lock 的 wheel 做成（.psl-pylib 的 wheel 行），文件没被改过（树摘要，和 venus-inputs.py 的 pylib_digest 同一算法）
PL=$S/gpu/venus/pylib
[ "$(awk '$1=="wheel" {print "wheel", $2, $3}' "$LOCK")" = "$(grep '^wheel ' "$PL/.psl-pylib" 2>/dev/null)" ] ||
  die "$PL 不是按 host.lock 的 wheel 做的（宿主：python3 simulator/gpu/venus/mesa-build.py 会重做）"
tree=$(cd "$PL" && find . -type f ! -path ./.psl-pylib ! -path '*/__pycache__/*' -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -d' ' -f1)
grep -qx "tree $tree" "$PL/.psl-pylib" || die "$PL 的文件和 .psl-pylib 记的不同（被改过）"
# 树摘要只算普通文件：符号链接一律不要（wheel 里没有）
[ -z "$(cd "$PL" && find . -type l | head -n 1)" ] || die "$PL 里有符号链接（不是 wheel 做出来的）"
trap 'sudo -n fstrim /var/cache/psl >/dev/null 2>&1 || true' EXIT
rm -rf "$B"; mkdir -p "$B"; cd "$B"
tar xf "$TB"
cd "mesa-$V"
P=$S/simulator/gpu/venus/patches/mesa-$V-0001-venus-opaque-fd-renderer-handle.patch
patch -p1 --no-backup-if-mismatch < "$P"
# Mesa 的 wrap 要联网取 venus-protocol v1.1.3（subprojects/venus-protocol.wrap）；离线：宿主先 git clone 到 WORK，这里拷进来
VP=$S/gpu/venus/src/venus-protocol-1.1.3
got=$(git -c safe.directory='*' -C "$VP" rev-parse HEAD 2>/dev/null || true)
[ "$got" = "$VENUS_PROTOCOL_COMMIT" ] || die "venus-protocol 不对：$VP 是 '${got}'，host.lock 是 $VENUS_PROTOCOL_COMMIT（宿主：python3 simulator/gpu/venus/mesa-build.py）"
cp -R "$VP" subprojects/venus-protocol-1.1.3
rm -rf subprojects/venus-protocol-1.1.3/.git
export PYTHONPATH=$PL PYTHONDONTWRITEBYTECODE=1
python3 -c 'import mako, yaml, packaging; print("mako", mako.__version__)'
cc=gcc; command -v ccache >/dev/null && cc="ccache gcc"
CC="$cc" CXX="${cc/gcc/g++}" meson setup "$B/build" . --wrap-mode=nodownload --prefix=/usr \
  -Dbuildtype=release -Db_ndebug=true \
  -Dplatforms=wayland -Dvulkan-drivers=virtio -Dgallium-drivers= -Dvulkan-layers= -Dtools= \
  -Dglx=disabled -Degl=disabled -Dgbm=disabled -Dgles1=disabled -Dgles2=disabled -Dopengl=false \
  -Dllvm=disabled -Dvalgrind=disabled -Dlibunwind=disabled -Dlmsensors=disabled -Dvideo-codecs= \
  -Dzstd=enabled -Dexpat=enabled > "$PSL_OUT/meson-setup.log" 2>&1 || { tail -40 "$PSL_OUT/meson-setup.log"; exit 1; }
ninja -C "$B/build" -j"$(nproc)" src/virtio/vulkan/libvulkan_virtio.so
cp "$B/build/src/virtio/vulkan/libvulkan_virtio.so" "$PSL_OUT/"
strip --strip-unneeded "$PSL_OUT/libvulkan_virtio.so"
{ echo "mesa $V ($MESA_SHA256)"
  echo "patch $(sha256sum "$P" | cut -d' ' -f1)  ${P#$S/}"
  echo "venus-protocol v1.1.3 $VENUS_PROTOCOL_COMMIT"
  echo "builder_kernel=$(uname -r)"; gcc --version | head -n1
  pacman -Q glibc libdrm wayland expat zstd 2>/dev/null
  echo "needed:"; readelf -d "$PSL_OUT/libvulkan_virtio.so" | grep NEEDED
} > "$PSL_OUT/build-info.txt"
# 跨进程共享探针（客体里两个进程经 opaque fd 共享一张图像，见 guest/vkshare-probe.c）
gcc -std=c11 -O2 -Wall -Wextra -Werror -o "$PSL_OUT/vkshare-probe" "$S/simulator/gpu/venus/guest/vkshare-probe.c" -lvulkan
# 设备核对工具（装进包里，psl displaytest --gpu venus 用来确认客体里选中的 ICD 实际是哪块设备）
gcc -std=c11 -O2 -Wall -Wextra -Werror -o "$PSL_OUT/psl-venus-device" "$S/simulator/gpu/venus/guest/vkdevice.c" -lvulkan
# 客体包 psl-gpu-venus（pkg/PKGBUILD）：同一份库 + 独立的 ICD 文件；SOURCE_DATE_EPOCH 固定，包可复现
PK=$B/pkg; rm -rf "$PK"; mkdir -p "$PK"
cp "$S/simulator/gpu/venus/pkg/PKGBUILD" "$S/simulator/gpu/venus/pkg/psl_venus_icd.json" "$PK/"
(cd "$PK" && SOURCE_DATE_EPOCH=1763596800 PKGDEST="$PSL_OUT" PSL_VENUS_LIB="$PSL_OUT/libvulkan_virtio.so" \
  PSL_VENUS_LICENSE="$B/mesa-$V/docs/license.rst" PSL_VENUS_INFO="$PSL_OUT/build-info.txt" \
  PSL_VENUS_DEVICE="$PSL_OUT/psl-venus-device" makepkg --nodeps --force --noconfirm > "$PSL_OUT/makepkg.log" 2>&1) || { tail -30 "$PSL_OUT/makepkg.log"; exit 1; }
(cd "$PSL_OUT" && sha256sum libvulkan_virtio.so vkshare-probe psl-venus-device psl-gpu-venus-*.pkg.tar.* > SHA256SUMS)
cat "$PSL_OUT/build-info.txt" "$PSL_OUT/SHA256SUMS"
