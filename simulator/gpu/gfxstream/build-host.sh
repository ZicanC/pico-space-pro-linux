#!/usr/bin/env bash
# M5.10.2 rutabaga/gfxstream route, host side build probe (macOS, Apple Silicon).
#
# Builds, in a separate build root that nothing else uses:
#   1. gfxstream host backend (libgfxstream_backend, Vulkan decoder only) against Homebrew
#      Vulkan headers/loader + MoltenVK,
#   2. rutabaga_gfx + its C interface (rutabaga_gfx_ffi) with the gfxstream feature,
#   3. QEMU 11.1.4 from the same pinned tarball stage B uses, configured with
#      --enable-rutabaga-gfx (adds virtio-gpu-rutabaga-pci), installed only under this root.
# It never touches stages/stageB/qemu/build-qemu-macos.py or the Vivian QEMU it builds.
#
# Usage: simulator/gpu/gfxstream/build-host.sh [fetch|gfxstream|rutabaga|qemu|probe|all|clean-intermediate]...
# Build root: $PSL_GFXSTREAM_ROOT, default $PSL_BUILD_DIR/work/gpu/gfxstream
#            ($PSL_BUILD_DIR defaults to ../pico-space-linux-build.nosync next to the repo).
# Logs: <root>/logs/<stage>.log. Prefix: <root>/prefix (pkg-config, libs, qemu-system-aarch64).
# Host deps (Homebrew): meson ninja pkgconf rust vulkan-headers vulkan-loader molten-vk glib
#                       pixman libslirp dtc python-setuptools.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../../.." && pwd)"
build_dir="${PSL_BUILD_DIR:-$(cd "$repo/.." && pwd)/pico-space-linux-build.nosync}"
root="${PSL_GFXSTREAM_ROOT:-$build_dir/work/gpu/gfxstream}"
dl="$root/dl" src="$root/src" bld="$root/build" prefix="$root/prefix" logs="$root/logs"
jobs="${PSL_GFXSTREAM_JOBS:-4}"

# ---- upstream pins (commit + sha256 of the GitHub archive tarball) ----
GFXSTREAM_COMMIT=f88db696baccd22ecf9eec61b0669b2f20108007   # github.com/google/gfxstream main, 2026-12-12
GFXSTREAM_SHA256=864b96b3827afa47df3d128d84bdc995000ce520d5540e41cd499dffa779680b
RUTABAGA_COMMIT=5b1daf876a5d5e9191f32ee4bd23215601f9d370    # github.com/magma-gpu/rutabaga_gfx main, 2026-12-12 (ffi 0.1.90)
RUTABAGA_SHA256=25639ed6714a10e7b0050b1316f9b52d8604ebce609e1286e2c1b1dfa027393c
# QEMU: same pinned tarball as stage B (stages/stageB/qemu/VERSION), read from its verified cache.
# shellcheck disable=SC1091
. "$repo/stages/stageB/qemu/VERSION"
QEMU_TARBALL="${PSL_QEMU_TARBALL:-$build_dir/work/stageb-qemu/cache/qemu/qemu-$QEMU_VERSION.tar.xz}"

QEMU_CONFIGURE=(
  --target-list=aarch64-softmmu --prefix="$prefix" --disable-download
  --enable-tcg --enable-hvf --enable-cocoa --enable-pixman --enable-slirp --enable-virtfs
  --enable-fdt=system --enable-rutabaga-gfx
  --disable-docs --disable-tools --disable-guest-agent --disable-plugins --disable-rust
  --disable-debug-info --extra-cflags=-I/opt/homebrew/include --extra-ldflags=-L/opt/homebrew/lib
)

export PKG_CONFIG_PATH="$prefix/lib/pkgconfig:/opt/homebrew/lib/pkgconfig:/opt/homebrew/share/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
export PATH="/opt/homebrew/bin:$PATH"

say() { printf '[gfxstream-host] %s\n' "$*" >&2; }
die() { say "失败：$*"; exit 1; }
run_logged() {  # run_logged <stage> <cmd...>: tee into the stage log, keep exit status
  local stage="$1"; shift
  mkdir -p "$logs"
  printf '\n$ %s\n' "$*" >>"$logs/$stage.log"
  "$@" >>"$logs/$stage.log" 2>&1 || { say "$stage 失败，见 $logs/$stage.log（末尾 30 行）："; tail -30 "$logs/$stage.log" >&2; return 1; }
}

fetch_one() {  # fetch_one <url> <file> <sha256> <dir-after-extract>
  local url="$1" f="$dl/$2" sum="$3" dir="$4"
  mkdir -p "$dl" "$src"
  [[ -f "$f" ]] || curl -fsSL -o "$f.part" "$url" && { [[ -f "$f" ]] || mv "$f.part" "$f"; }
  local got; got="$(shasum -a 256 "$f" | cut -d' ' -f1)"
  [[ "$got" == "$sum" ]] || die "$2 sha256 $got != $sum"
  [[ -d "$src/$dir" ]] || tar -xzf "$f" -C "$src"
}

stage_fetch() {
  fetch_one "https://github.com/google/gfxstream/archive/$GFXSTREAM_COMMIT.tar.gz" \
    "gfxstream-${GFXSTREAM_COMMIT:0:8}.tar.gz" "$GFXSTREAM_SHA256" "gfxstream-$GFXSTREAM_COMMIT"
  fetch_one "https://github.com/magma-gpu/rutabaga_gfx/archive/$RUTABAGA_COMMIT.tar.gz" \
    "rutabaga-${RUTABAGA_COMMIT:0:8}.tar.gz" "$RUTABAGA_SHA256" "rutabaga_gfx-$RUTABAGA_COMMIT"
  [[ -f "$QEMU_TARBALL" ]] || die "缺 QEMU 压缩包 ${QEMU_TARBALL}（先跑阶段 B 的 QEMU 取包/校验）"
  local got; got="$(shasum -a 256 "$QEMU_TARBALL" | cut -d' ' -f1)"
  [[ "$got" == "$QEMU_SHA256" ]] || die "QEMU sha256 $got != $QEMU_SHA256"
  [[ -d "$src/qemu-$QEMU_VERSION" ]] || tar -xJf "$QEMU_TARBALL" -C "$src"
  say "源码就绪：$src"
}

stage_gfxstream() {
  local s="$src/gfxstream-$GFXSTREAM_COMMIT" b="$bld/gfxstream"
  [[ -f "$b/build.ninja" ]] || run_logged gfxstream meson setup "$b" "$s" \
    --prefix="$prefix" --libdir=lib --buildtype=release -Ddefault_library=shared \
    -Dgfxstream-build=host -Ddecoders=auto -Dlog-level=warn
  run_logged gfxstream meson compile -C "$b" -j "$jobs"
  run_logged gfxstream meson install -C "$b"
  say "gfxstream 宿主后端已装到 $prefix/lib"
}

stage_rutabaga() {
  local s="$src/rutabaga_gfx-$RUTABAGA_COMMIT"
  # cargo honours PKG_CONFIG_PATH for gfxstream_backend (rutabaga build.rs).
  run_logged rutabaga env CARGO_TARGET_DIR="$bld/rutabaga" \
    cargo build --release --locked --manifest-path "$s/ffi/Cargo.toml" --features gfxstream -j "$jobs"
  mkdir -p "$prefix/lib/pkgconfig" "$prefix/include/rutabaga_gfx"
  cp "$bld/rutabaga/release/librutabaga_gfx_ffi.dylib" "$prefix/lib/"
  install_name_tool -id "$prefix/lib/librutabaga_gfx_ffi.dylib" "$prefix/lib/librutabaga_gfx_ffi.dylib"
  cp "$s/ffi/src/include/rutabaga_gfx_ffi.h" "$prefix/include/rutabaga_gfx/"
  local ver; ver="$(sed -n 's/^version = "\(.*\)"/\1/p' "$s/ffi/Cargo.toml" | head -1)"
  cat >"$prefix/lib/pkgconfig/rutabaga_gfx_ffi.pc" <<EOF
prefix=$prefix
libdir=\${prefix}/lib
includedir=\${prefix}/include
Name: rutabaga_gfx_ffi
Description: C FFI bindings to Rutabaga VGI (gfxstream feature)
Version: $ver
Libs: -L\${libdir} -lrutabaga_gfx_ffi
Cflags: -I\${includedir}
EOF
  say "rutabaga_gfx_ffi $ver 已装到 $prefix"
}

stage_qemu() {
  local s="$src/qemu-$QEMU_VERSION" b="$bld/qemu"
  local want; want="$(printf '%s\n' "${QEMU_CONFIGURE[@]}")"
  if [[ ! -f "$b/build.ninja" || "$(cat "$b/.psl-configure-args" 2>/dev/null)" != "$want" ]]; then
    rm -rf "$b"; mkdir -p "$b"
    (cd "$b" && run_logged qemu "$s/configure" --python="${PSL_QEMU_PYTHON:-/opt/homebrew/bin/python3.14}" "${QEMU_CONFIGURE[@]}")
    printf '%s' "$want" >"$b/.psl-configure-args"
  fi
  run_logged qemu ninja -C "$b" -j "$jobs" qemu-system-aarch64
  mkdir -p "$prefix/bin"
  cp "$b/qemu-system-aarch64" "$prefix/bin/"
  # HVF needs the hypervisor entitlement (same as stage B's macOS build).
  cat >"$b/entitlements.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>com.apple.security.hypervisor</key><true/></dict></plist>
EOF
  xattr -c "$prefix/bin/qemu-system-aarch64"   # codesign refuses Finder/provenance xattrs
  codesign -s - --force --entitlements "$b/entitlements.plist" "$prefix/bin/qemu-system-aarch64"
  # Firmware/keymaps the binary looks up next to its build tree are found via -L at run time.
  say "QEMU 已装到 $prefix/bin/qemu-system-aarch64"
}

stage_probe() {
  local q="$prefix/bin/qemu-system-aarch64" out="$logs/probe.txt"
  [[ -x "$q" ]] || die "缺 $q"
  {
    echo "# probe $(date -u +%FT%TZ)"
    "$q" --version
    echo "## -device help | rutabaga/virtio-gpu"
    "$q" -device help 2>&1 | grep -E 'virtio-gpu|virtio-vga' || true
    echo "## virtio-gpu-rutabaga-pci,help"
    "$q" -device virtio-gpu-rutabaga-pci,help 2>&1 || true
    echo "## linked libs"
    otool -L "$q" | grep -Ei 'rutabaga|gfxstream|vulkan|molten' || true
    otool -L "$prefix/lib/librutabaga_gfx_ffi.dylib" | grep -Ei 'gfxstream|vulkan' || true
    otool -L "$prefix/lib/libgfxstream_backend"*.dylib | grep -Ei 'vulkan|molten' || true
  } | tee "$out"
}

stage_clean() {  # keep prefix/, logs/, dl/, runs/, compositor/; drop the big intermediates
  rm -rf "$bld/rutabaga/release/deps" "$bld/rutabaga/release/build" "$bld/rutabaga/release/incremental" \
         "$bld/qemu"/*.p "$bld/gfxstream"/*/*.p "$bld/qemu-vivian/build"/*.p \
         "$src/gfxstream-$GFXSTREAM_COMMIT" "$src/rutabaga_gfx-$RUTABAGA_COMMIT"   # re-extracted from dl/ by fetch
  # keep src/qemu-*/pc-bios (run-time -L) and the build.ninja trees (configure stamps)
  du -sh "$root" >&2
}

[[ $# -gt 0 ]] || set -- all
for st in "$@"; do
  case "$st" in
    fetch) stage_fetch ;;
    gfxstream) stage_gfxstream ;;
    rutabaga) stage_rutabaga ;;
    qemu) stage_qemu ;;
    probe) stage_probe ;;
    all) stage_fetch; stage_gfxstream; stage_rutabaga; stage_qemu; stage_probe ;;
    clean-intermediate) stage_clean ;;
    *) die "未知阶段 $st" ;;
  esac
done
