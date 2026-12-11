#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# model-version.sh - print (or --write qemu/MODEL_VERSION) the identity of the device model build
# (P3 freeze, owner ref-a): overlay tree sha256 (sha256 over the sorted 'sha256  ./path' list of
# every file under qemu/overlay), patch set sha256, QEMU release, and the binary sha256 + build
# time of the given docker volume (default psl-stageb-qemu).
#
#   [QEMU_VOLUME=psl-stageb-qemu] [MODEL_BUILD_TAG=p3-ref-a] qemu/test/p3/model-version.sh [--write] [--check]
# --check: exit 1 when the volume's binary or the overlay tree differ from qemu/MODEL_VERSION.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../../env.sh"
source "$STAGEB_DIR/qemu/VERSION"
VOL=${QEMU_VOLUME:-psl-stageb-qemu}
Q=$STAGEB_DIR/qemu
tree=$(cd "$Q/overlay" && find . -type f | LC_ALL=C sort | xargs shasum -a 256 | shasum -a 256 | cut -c1-64)
nfiles=$(cd "$Q/overlay" && find . -type f | wc -l | tr -d ' ')
patches=$(cd "$Q/patches" && find . -type f | LC_ALL=C sort | xargs shasum -a 256 | shasum -a 256 | cut -c1-64)
bin=$(docker run --rm -v "$VOL:/q:ro" "$BASE_IMAGE" sh -c \
  'b=/q/install/bin/qemu-system-aarch64; echo "$(sha256sum $b | cut -c1-64) $(date -u -r $b +%FT%TZ)"')
bsha=${bin%% *}; btime=${bin#* }
text="# qemu/MODEL_VERSION - frozen device model of P3 (written by qemu/test/p3/model-version.sh)
model=vivian-ep
build_id=${MODEL_BUILD_TAG:-p3-ref-a}-$btime
qemu_release=$QEMU_VERSION (sha256 $QEMU_SHA256)
overlay_tree_sha256=$tree
overlay_files=$nfiles
patches_tree_sha256=$patches
qemu_binary_sha256=$bsha
qemu_binary_built=$btime
qemu_volume=$VOL
reference=docs/p3-reference.md, out/p3/a/${MODEL_NOTE:+
$MODEL_NOTE}"
case "${1:-}" in
  --write) printf '%s\n' "$text" > "$Q/MODEL_VERSION"; cat "$Q/MODEL_VERSION" ;;
  --check)
    [ -f "$Q/MODEL_VERSION" ] || { echo "no qemu/MODEL_VERSION"; exit 1; }
    want_tree=$(sed -n 's/^overlay_tree_sha256=//p' "$Q/MODEL_VERSION")
    want_bin=$(sed -n 's/^qemu_binary_sha256=//p' "$Q/MODEL_VERSION")
    ok=1
    [ "$tree" = "$want_tree" ] || { echo "overlay tree differs: $tree != $want_tree"; ok=0; }
    [ "$bsha" = "$want_bin" ] || { echo "binary of $VOL differs: $bsha != $want_bin"; ok=0; }
    [ $ok = 1 ] && echo "MODEL_VERSION matches (tree $tree, binary $bsha on $VOL)"
    [ $ok = 1 ] ;;
  *) printf '%s\n' "$text" ;;
esac
