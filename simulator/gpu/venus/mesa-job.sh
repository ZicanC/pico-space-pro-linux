#!/bin/bash
# M5.10 Venus 第二轮：客体 Venus 驱动 = Mesa 26.3.1（与客体里 ALARM 的 vulkan-virtio 1:26.3.1-3 同一版本）
#                                     + patches/mesa-26.3.1-0001-venus-opaque-fd-renderer-handle.patch
# 只编 Venus（-Dvulkan-drivers=virtio，不编 Gallium、GL、LLVM），产物是一个 libvulkan_virtio.so，
# 客体里由 guest/desktop.sh、guest/run.sh 盖在包里的同名文件上（不重新打包）。
# Builder VM 的 glibc、libdrm、wayland、expat、zstd 与合成器 rootfs 的版本逐项相同（packages.lock 对 packages.manifest）。
# 在 Builder VM 里运行（WORK 只读，结果写 $PSL_OUT）：
#   tools/workspace.py psl builder job --start --collect gpu/venus/mesa simulator/gpu/venus/mesa-job.sh
# 输入：WORK/gpu/venus/src/dl/mesa-26.3.1.tar.xz（sha256 见 MESA_SHA256），WORK/gpu/venus/src/venus-protocol-1.1.3（git），WORK/gpu/venus/pylib（mako、markupsafe、pyyaml、packaging 的
#       纯 Python 部分，build-host.sh 的 venv 里拷来；Builder VM 没有 python-mako）。
# 同一个作业还打客体包 psl-gpu-venus（pkg/PKGBUILD），顺带编 guest/vkshare-probe.c（gcc，链 Builder VM 的 vulkan-icd-loader）。
# 用完清理：... psl builder job --start simulator/gpu/venus/mesa-job.sh --clean
set -euo pipefail
: "${PSL_OUT:?由 psl builder job 运行}"
S=${PSL_SRC:-/psl/src}
V=26.3.1
MESA_SHA256=4e4e438eac7b840a9383988cbb7c08dad8041da544b9319fc26d319fa7348961
VENUS_PROTOCOL_COMMIT=ca19b6358d7cc491bc3e4de76f04c6700876a8fa   # v1.1.3
B=/var/cache/psl/build/venus-mesa
if [ "${1:-}" = --clean ]; then
  rm -rf "$B"; sudo -n fstrim /var/cache/psl >/dev/null 2>&1 || true; echo "removed $B"; exit 0
fi
TB=$S/gpu/venus/src/dl/mesa-$V.tar.xz
echo "$MESA_SHA256  $TB" | sha256sum -c -
trap 'sudo -n fstrim /var/cache/psl >/dev/null 2>&1 || true' EXIT
rm -rf "$B"; mkdir -p "$B"; cd "$B"
tar xf "$TB"
cd "mesa-$V"
P=$S/simulator/gpu/venus/patches/mesa-$V-0001-venus-opaque-fd-renderer-handle.patch
patch -p1 --no-backup-if-mismatch < "$P"
# Mesa 的 wrap 要联网取 venus-protocol v1.1.3（subprojects/venus-protocol.wrap）；离线：宿主先 git clone 到 WORK，这里拷进来
VP=$S/gpu/venus/src/venus-protocol-1.1.3
got=$(git -c safe.directory='*' -C "$VP" rev-parse HEAD 2>/dev/null || true)
[ "$got" = "$VENUS_PROTOCOL_COMMIT" ] || {
  echo "venus-protocol 不对：$VP 是 '${got}'（宿主：git clone --depth 1 --branch v1.1.3 https://gitlab.freedesktop.org/virgl/venus-protocol.git）" >&2; exit 1; }
cp -R "$VP" subprojects/venus-protocol-1.1.3
rm -rf subprojects/venus-protocol-1.1.3/.git
export PYTHONPATH=$S/gpu/venus/pylib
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
