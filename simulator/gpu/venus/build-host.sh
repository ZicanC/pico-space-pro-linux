#!/bin/bash
# M5.10 Venus 宿主后端（macOS / Apple silicon）：virglrenderer（开 Venus）+ 带它的 QEMU 11.1.4。
# 单独的构建根 WORK/gpu/venus/，不碰 stages/stageB 和现有的 macOS 版 Vivian QEMU。
#
#   simulator/gpu/venus/build-host.sh            全部（已构建的步骤按标记跳过）
#   simulator/gpu/venus/build-host.sh --clean    删掉 build/ prefix/ 后重建（源码和下载保留）
#
# 宿主 Vulkan 用 Homebrew 的 MoltenVK + vulkan-loader（virglrenderer 运行时 dlopen libvulkan.dylib）。
# 需要：Xcode 命令行工具；brew install meson ninja pkgconf glib pixman libslirp dtc libepoxy \
#        molten-vk vulkan-loader vulkan-headers vulkan-tools python-setuptools
#
# 固定的输入：
#   virglrenderer 上游主线提交 VIRGL_COMMIT（1.3.0 发布版没有 macOS 的 Venus 支持，见 docs/simulator/gpu-venus.md）
#   QEMU：stages/stageB/qemu/VERSION 的压缩包（构建副本 stageb-qemu/cache/qemu/，sha256 校验）
#         + patches/qemu-0001…0006（见各补丁头）
#   virglrenderer 另加 patches/virglrenderer-*.patch（M5.10 第二轮：macOS 上跨进程共享的图像改成线性）
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../../.." && pwd)
WORK=${PSL_WORK:-$(cd "$REPO/../pico-space-linux-build.nosync/work" && pwd)}
G=$WORK/gpu/venus
VIRGL_URL=https://gitlab.freedesktop.org/virgl/virglrenderer.git
VIRGL_COMMIT=9dd172116e7939ebb570b2b2f32633c968ca35e3     # 2026-12-11 主线
# QEMU configure 要 tomllib 和 setuptools：Homebrew 的 python3（3.14，带 python-setuptools）。3.15 下 mkvenv 找不到 wheel。
QEMU_PY=${PSL_QEMU_PYTHON:-/opt/homebrew/bin/python3.14}
JOBS=${JOBS:-4}
log() { echo "[$(date +%H:%M:%S)] $*"; }
die() { log "错误: $*"; exit 1; }

[ "${1:-}" = --clean ] && { log "删除 $G/build $G/prefix"; rm -rf "$G/build" "$G/prefix"; }
for t in meson ninja pkg-config git codesign; do command -v $t >/dev/null || die "没有 $t"; done
[ -e /opt/homebrew/lib/libvulkan.dylib ] || die "没有 Homebrew vulkan-loader"
[ -e /opt/homebrew/etc/vulkan/icd.d/MoltenVK_icd.json ] || die "没有 Homebrew molten-vk"
mkdir -p "$G/src" "$G/build" "$G/prefix"

# Python 虚拟环境：virglrenderer 生成代码要 mako 和 pyyaml
if [ ! -x "$G/venv/bin/python3" ]; then
  log "建 venv（mako pyyaml）"
  python3 -m venv "$G/venv"
  "$G/venv/bin/pip" -q install mako pyyaml
fi

# ---- virglrenderer ----
V=$G/src/virglrenderer-main
if [ ! -d "$V/.git" ]; then
  log "取 virglrenderer $VIRGL_COMMIT"
  git init -q "$V"
  git -C "$V" remote add origin "$VIRGL_URL"
fi
if [ "$(git -C "$V" rev-parse HEAD 2>/dev/null)" != "$VIRGL_COMMIT" ]; then
  git -C "$V" fetch -q --depth 1 origin "$VIRGL_COMMIT"
  git -C "$V" checkout -q "$VIRGL_COMMIT"
fi
VPATCHES=$(cd "$HERE/patches" && cat virglrenderer-*.patch 2>/dev/null | shasum -a 256 | cut -d' ' -f1)
VSTAMP="$VIRGL_COMMIT+$VPATCHES"
if [ "$(cat "$V/.psl-patches" 2>/dev/null)" != "$VPATCHES" ]; then
  log "virglrenderer 打补丁"
  git -C "$V" checkout -q -- . && git -C "$V" clean -qfd
  for p in "$HERE"/patches/virglrenderer-*.patch; do [ -f "$p" ] && git -C "$V" apply "$p"; done
  echo "$VPATCHES" > "$V/.psl-patches"
fi
if [ ! -e "$G/prefix/lib/libvirglrenderer.1.dylib" ] || [ "$(cat "$G/build/.virgl-commit" 2>/dev/null)" != "$VSTAMP" ]; then
  log "构建 virglrenderer（venus=true）"
  rm -rf "$G/build/virglrenderer"
  PATH=$G/venv/bin:$PATH meson setup "$G/build/virglrenderer" "$V" --prefix="$G/prefix" \
    -Dvenus=true -Dbuildtype=release -Dtests=false
  PATH=$G/venv/bin:$PATH ninja -C "$G/build/virglrenderer" -j"$JOBS" install
  echo "$VSTAMP" > "$G/build/.virgl-commit"
fi

# ---- QEMU ----
# shellcheck disable=SC1091
. "$REPO/stages/stageB/qemu/VERSION"
TB=$WORK/stageb-qemu/cache/qemu/qemu-$QEMU_VERSION.tar.xz
[ -f "$TB" ] || die "没有 ${TB}（先跑 stages/stageB/qemu/fetch-qemu.sh）"
Q=$G/src/qemu-$QEMU_VERSION
PATCHES=$(cd "$HERE/patches" && cat qemu-*.patch | shasum -a 256 | cut -d' ' -f1)
if [ "$(cat "$Q/.psl-patches" 2>/dev/null)" != "$PATCHES" ]; then
  echo "$QEMU_SHA256  $TB" | shasum -a 256 -c - >/dev/null || die "QEMU 压缩包 sha256 不符"
  log "解包 QEMU $QEMU_VERSION 并打补丁"
  rm -rf "$Q"
  tar -C "$G/src" -xJf "$TB"
  for p in "$HERE"/patches/qemu-*.patch; do patch -s -p1 -d "$Q" < "$p"; done
  echo "$PATCHES" > "$Q/.psl-patches"
  rm -rf "$G/build/qemu"
fi
if [ ! -e "$G/build/qemu/build.ninja" ]; then
  log "配置 QEMU"
  mkdir -p "$G/build/qemu"
  (cd "$G/build/qemu" && PKG_CONFIG_PATH=$G/prefix/lib/pkgconfig:/opt/homebrew/lib/pkgconfig "$Q/configure" \
    --python="$QEMU_PY" --target-list=aarch64-softmmu --without-default-features --disable-download \
    --enable-tcg --enable-hvf --enable-cocoa --enable-pixman --enable-slirp --enable-virtfs --enable-virglrenderer --disable-opengl \
    --enable-fdt=system --disable-docs --disable-tools --disable-guest-agent --disable-plugins --disable-rust \
    --disable-debug-info --audio-drv-list= --extra-cflags=-I/opt/homebrew/include --extra-ldflags=-L/opt/homebrew/lib)
fi
log "构建 QEMU"
ninja -C "$G/build/qemu" -j"$JOBS" qemu-system-aarch64     # 构建时已带 HVF 授权签名（ad hoc）
BIN=$G/build/qemu/qemu-system-aarch64
grep -q com.apple.security.hypervisor <<< "$(codesign -d --entitlements - "$BIN" 2>&1)" || die "QEMU 没有 HVF 授权"
grep -q virtio-gpu-gl-pci <<< "$("$BIN" -device help 2>&1)" || die "QEMU 里没有 virtio-gpu-gl-pci"

# ---- mtltrace（第 3 步：Metal 命令缓冲记录器，替代没有 Xcode 时用不了的 Metal System Trace）----
mkdir -p "$G/mtltrace"
clang -dynamiclib -fobjc-arc -O2 -Wall -Werror -framework Foundation -framework Metal \
  -o "$G/mtltrace/libpslmtltrace.dylib" "$HERE/mtltrace/mtltrace.m"

{
  echo "date: $(date -u +%FT%TZ)"
  echo "host: $(sw_vers -productName) $(sw_vers -productVersion) $(uname -m) $(sysctl -n machdep.cpu.brand_string)"
  echo "virglrenderer: $VIRGL_URL @ $VIRGL_COMMIT + patches $VPATCHES"
  echo "libvirglrenderer sha256: $(shasum -a 256 "$G/prefix/lib/libvirglrenderer.1.dylib" | cut -d' ' -f1)"
  echo "virgl_render_server sha256: $(shasum -a 256 "$G/prefix/libexec/virgl_render_server" | cut -d' ' -f1)"
  echo "qemu: $QEMU_VERSION ($QEMU_SHA256) + patches $PATCHES"
  echo "qemu-system-aarch64 sha256: $(shasum -a 256 "$BIN" | cut -d' ' -f1)"
  echo "moltenvk: $(brew list --versions molten-vk 2>/dev/null)"
  echo "vulkan-loader: $(brew list --versions vulkan-loader 2>/dev/null)"
  echo "device: $("$BIN" -device virtio-gpu-gl-pci,help 2>&1 | grep -E 'venus|blob|hostmem' | tr -s ' ' | tr '\n' ';')"
} > "$G/BUILD-INFO.txt"
cat "$G/BUILD-INFO.txt"
