#!/usr/bin/env bash
# Runs INSIDE the tool container; started by build-qemu.sh (do not run on the host).
#   /stageb      stageb-qemu (bind mount): cache/qemu/<tarball>, qemu/overlay, qemu/patches
#   /overlay     (ro, optional) overlay tree outside stageb-qemu (QEMU_OVERLAY of build-qemu.sh)
#   OVERLAY      container path of the overlay tree to sync (default /stageb/qemu/overlay)
#   /qemu-build  docker volume (QEMU_VOLUME, default psl-stageb-qemu):
#                  src/qemu-<ver>/   extracted source + overlay + patches
#                  build/            meson/ninja build tree (incremental)
#                  install/          --prefix
#                  state/            stamps, overlay manifest, pristine copies of patched files
set -euo pipefail

: "${QEMU_VERSION:?}" "${QEMU_SHA256:?}"
JOBS="${JOBS:-6}"
B=/qemu-build
SRC="$B/src/qemu-$QEMU_VERSION"
BUILD="$B/build"
PREFIX="$B/install"
STATE="$B/state"
TARBALL="/stageb/cache/qemu/qemu-$QEMU_VERSION.tar.xz"
OVERLAY="${OVERLAY:-/stageb/qemu/overlay}"
PATCHES=/stageb/qemu/patches

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
die() { log "ERROR: $*"; exit 1; }
now() { date +%s.%N; }
since() { awk -v a="$1" -v b="$(now)" 'BEGIN { printf "%.1f", b - a }'; }

# Minimal aarch64 system emulator: TCG only, no UI, no tools, no docs, no optional libraries.
# --without-default-features turns every "auto" feature off; what we need is switched on again.
CONFIGURE_ARGS=(
  "--prefix=$PREFIX"
  --target-list=aarch64-softmmu
  --without-default-features
  --disable-download
  --enable-tcg
  --enable-fdt=system
  --disable-kvm
  --disable-docs
  --disable-tools
  --disable-guest-agent
  --disable-gtk --disable-sdl --disable-vnc --disable-opengl --disable-curses
  --disable-plugins
  --disable-rust
  --disable-debug-info
  --enable-werror
  --audio-drv-list=
)
if [ -n "${QEMU_CONFIGURE_EXTRA:-}" ]; then
  # shellcheck disable=SC2206  # intentional word splitting of the extra arguments
  CONFIGURE_ARGS+=(${QEMU_CONFIGURE_EXTRA})
fi

T_ALL="$(now)"

# ---------------------------------------------------------------- 1. source tree
extract_source() {
  if [ "$(cat "$STATE/extracted" 2>/dev/null || true)" = "$QEMU_VERSION $QEMU_SHA256" ] && [ -d "$SRC" ]; then
    return 0
  fi
  local t; t="$(now)"
  log "extracting qemu-$QEMU_VERSION (new pin or empty volume: source, build and install trees are reset)"
  rm -rf "$B/src" "$BUILD" "$PREFIX" "$STATE" "$B/stage"
  mkdir -p "$B/src" "$STATE"
  # roms/<project>/ are firmware *source* trees (edk2, u-boot, ...) that an aarch64-softmmu
  # build never reads; the prebuilt blobs it does use live in pc-bios/ and are kept.
  tar -xJf "$TARBALL" -C "$B/src" --no-same-owner --exclude="qemu-$QEMU_VERSION/roms/*/*"
  ( cd "$SRC" && find . -type f | sed 's|^\./||' | LC_ALL=C sort ) > "$STATE/upstream.files"
  echo "$QEMU_VERSION $QEMU_SHA256" > "$STATE/extracted"
  log "TIMING extract $(since "$t") s"
}

# ---------------------------------------------------------------- 2. overlay
# overlay/<path> is copied to <src>/<path>. Only files whose content changed are written, so
# ninja rebuilds exactly what depends on them. Files that left the overlay are removed again.
# The overlay may only ADD files: changes to upstream files belong in patches/.
sync_overlay() {
  local old="$STATE/overlay.manifest" new="$STATE/overlay.manifest.new" f
  touch "$old"
  if [ -d "$OVERLAY" ]; then
    ( cd "$OVERLAY" && find . -type f ! -name '.*' ! -name '*~' ! -name '*.orig' ! -name '*.rej' \
        | sed 's|^\./||' | LC_ALL=C sort ) > "$new"
  else
    : > "$new"
  fi
  while IFS= read -r f; do
    grep -qxF -- "$f" "$new" && continue
    rm -f "$SRC/$f"
    rmdir -p --ignore-fail-on-non-empty "$(dirname "$SRC/$f")" 2>/dev/null || true
    log "overlay: removed $f"
  done < "$old"
  while IFS= read -r f; do
    if grep -qxF -- "$f" "$STATE/upstream.files"; then
      die "overlay/$f would replace an upstream file; modify upstream files with patches/*.patch"
    fi
    if ! cmp -s "$OVERLAY/$f" "$SRC/$f"; then
      mkdir -p "$(dirname "$SRC/$f")"
      cp "$OVERLAY/$f" "$SRC/$f"
      log "overlay: updated $f"
    fi
  done < "$new"
  mv "$new" "$old"
}

# ---------------------------------------------------------------- 3. patches
# All patches/*.patch (-p1, sorted by name) are applied to pristine copies of the files they
# touch in a staging directory; the result is copied into the source tree only where it differs.
# Editing, adding or dropping a patch therefore always converges, and an unchanged patch set
# touches nothing (no spurious rebuilds).
apply_patches() {
  local pristine="$STATE/pristine" absent="$STATE/pristine-absent" stage="$B/stage"
  local touched="$STATE/patched.files" known="$STATE/patched.known" p f want
  local -a patches=()
  shopt -s nullglob; patches=("$PATCHES"/*.patch); shopt -u nullglob

  : > "$touched"
  for p in ${patches[@]+"${patches[@]}"}; do
    # paths named by the ---/+++ header lines of a -p1 unified diff (minus /dev/null)
    sed -n -E 's#^(---|\+\+\+) [^/[:space:]]*/([^[:space:]]*).*#\2#p' "$p" \
      | { grep -vxF 'dev/null' || true; } >> "$touched"
  done
  LC_ALL=C sort -u -o "$touched" "$touched"

  rm -rf "$stage"; mkdir -p "$stage" "$pristine" "$absent"
  while IFS= read -r f; do
    if grep -qxF -- "$f" "$STATE/overlay.manifest"; then
      die "patch touches overlay file $f; edit the overlay file instead"
    fi
    # first time this file is named by a patch: it is still pristine in the source tree
    if [ ! -e "$pristine/$f" ] && [ ! -e "$absent/$f" ]; then
      if [ -e "$SRC/$f" ]; then
        mkdir -p "$(dirname "$pristine/$f")"; cp -p "$SRC/$f" "$pristine/$f"
      else
        mkdir -p "$(dirname "$absent/$f")"; : > "$absent/$f"
      fi
    fi
    if [ -e "$pristine/$f" ]; then
      mkdir -p "$(dirname "$stage/$f")"; cp -p "$pristine/$f" "$stage/$f"
    fi
  done < "$touched"

  for p in ${patches[@]+"${patches[@]}"}; do
    patch -d "$stage" -p1 -F0 -N -s --batch --no-backup-if-mismatch < "$p" \
      || die "patches/$(basename "$p") does not apply to pristine qemu-$QEMU_VERSION"
  done

  # reconcile every file that is, or ever was, changed by a patch
  { ( cd "$pristine" && find . -type f ); ( cd "$absent" && find . -type f ); } \
    | sed 's|^\./||' | LC_ALL=C sort -u > "$known"
  while IFS= read -r f; do
    want=""
    if grep -qxF -- "$f" "$touched"; then
      if [ -e "$stage/$f" ]; then want="$stage/$f"; fi
    elif [ -e "$pristine/$f" ]; then
      want="$pristine/$f"
    fi
    if [ -n "$want" ]; then
      if ! cmp -s "$want" "$SRC/$f"; then
        mkdir -p "$(dirname "$SRC/$f")"
        # keep the mode (scripts stay executable) but NOT the mtime: ninja must see the change
        cp --preserve=mode "$want" "$SRC/$f"
        log "patches: updated $f"
      fi
    elif [ -e "$SRC/$f" ]; then
      rm -f "$SRC/$f"
      log "patches: removed $f"
    fi
  done < "$known"
  rm -rf "$stage"
  log "patches: ${#patches[@]} applied ($(wc -l < "$touched" | tr -d ' ') upstream files changed)"
}

# ---------------------------------------------------------------- 4. configure
configure_build() {
  local want; want="$(printf '%s\n' "${CONFIGURE_ARGS[@]}")"
  if [ -f "$BUILD/build.ninja" ] && [ "$(cat "$BUILD/.psl-configure-args" 2>/dev/null || true)" = "$want" ]; then
    return 0
  fi
  local t; t="$(now)"
  log "configure: ${CONFIGURE_ARGS[*]}"
  rm -rf "$BUILD"; mkdir -p "$BUILD"
  ( cd "$BUILD" && "$SRC/configure" "${CONFIGURE_ARGS[@]}" )
  printf '%s\n' "$want" > "$BUILD/.psl-configure-args"
  log "TIMING configure $(since "$t") s"
}

# ---------------------------------------------------------------- 5. build + install
# "ninja all" would also compile ~200 unit/qtest executables. Build exactly the targets that
# "meson install" installs (the emulator and its data files) and nothing else.
build_and_install() {
  local t meson="$BUILD/pyvenv/bin/meson" targets
  t="$(now)"
  # reconfigure first if a meson.build/Kconfig changed, so that the target list is current
  ninja -C "$BUILD" build.ninja
  targets="$("$meson" introspect --targets "$BUILD" | python3 -c '
import json, os, sys
build = sys.argv[1]
out = []
for t in json.load(sys.stdin):
    if t.get("installed"):
        out += [os.path.relpath(f, build) for f in t["filename"]]
print("\n".join(sorted(set(out))))' "$BUILD")"
  [ -n "$targets" ] || die "no installable targets found"
  log "ninja -j$JOBS: $(echo "$targets" | tr '\n' ' ')"
  # shellcheck disable=SC2086
  ninja -C "$BUILD" -j"$JOBS" $targets
  log "TIMING build $(since "$t") s"

  t="$(now)"
  "$meson" install -C "$BUILD" --no-rebuild --only-changed --quiet
  log "TIMING install $(since "$t") s"
}

extract_source
t="$(now)"
sync_overlay
apply_patches
log "TIMING overlay+patches $(since "$t") s"
configure_build
build_and_install

QEMU="$PREFIX/bin/qemu-system-aarch64"
"$QEMU" --version | sed -n 1p
"$QEMU" -M virt -device help | grep -F '"vivian-ep"' \
  || die "the built qemu-system-aarch64 does not know the vivian-ep device"
log "OVERLAY $OVERLAY ($(wc -l < "$STATE/overlay.manifest" | tr -d ' ') files)"
log "SIZE src=$(du -sm "$B/src" | cut -f1)M build=$(du -sm "$BUILD" | cut -f1)M install=$(du -sm "$PREFIX" | cut -f1)M state=$(du -sm "$STATE" | cut -f1)M binary=$(du -m "$QEMU" | cut -f1)M"
log "TIMING total $(since "$T_ALL") s"
