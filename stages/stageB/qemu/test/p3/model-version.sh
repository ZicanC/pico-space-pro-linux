#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# model-version.sh - print (or --write qemu/MODEL_VERSION) the identity of the device model build
# (P3 freeze, owner ref-a): overlay tree sha256 (sha256 over the sorted 'sha256  ./path' list of
# every file under qemu/overlay), patch set sha256, QEMU release, and the binary sha256 + build
# time of the reference build. The binary comes from the native macOS build (out/macos/, made by
# qemu/build-qemu-macos.py; QEMU_BIN=<path> picks another) unless PSL_BUILD_BACKEND=docker or
# QEMU_VOLUME is set, which read it from that docker volume (default psl-stageb-qemu) as before.
#
#   [QEMU_BIN=<path> | QEMU_VOLUME=psl-stageb-qemu] [MODEL_BUILD_TAG=p3-ref-a] qemu/test/p3/model-version.sh [--write] [--check]
# --check: exit 1 when the overlay tree differs from qemu/MODEL_VERSION, or when the binary differs and was
# recorded from the same source (qemu_binary_from); a Linux volume and a macOS build never have the same
# binary, so a check against the other source compares the tree and says so.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../../env.sh"
source "$STAGEB_DIR/qemu/VERSION"
VOL=${QEMU_VOLUME:-psl-stageb-qemu}
if [ -z "${QEMU_VOLUME:-}" ] && [ "${PSL_BUILD_BACKEND:-builder}" != docker ]; then
  BIN=${QEMU_BIN:-$STAGEB_DIR/out/macos/qemu-system-aarch64}
  [ -f "$BIN" ] || { echo "no QEMU binary at $BIN (qemu/build-qemu-macos.py, or QEMU_BIN=)"; exit 1; }
  from="native:${BIN#"$STAGEB_DIR"/}"
else
  stageb_docker_gate "不设 QEMU_VOLUME：读原生构建 out/macos/qemu-system-aarch64（QEMU_BIN=<路径> 选别的）"   # 下面的 docker run 在 $(...) 里
  BIN=; from="volume:$VOL"
fi
Q=$STAGEB_DIR/qemu
tree=$(cd "$Q/overlay" && find . -type f | LC_ALL=C sort | xargs shasum -a 256 | shasum -a 256 | cut -c1-64)
nfiles=$(cd "$Q/overlay" && find . -type f | wc -l | tr -d ' ')
patches=$(cd "$Q/patches" && find . -type f | LC_ALL=C sort | xargs shasum -a 256 | shasum -a 256 | cut -c1-64)
if [ -n "$BIN" ]; then
  bin="$(shasum -a 256 "$BIN" | cut -c1-64) $(date -u -r "$BIN" +%FT%TZ)"
else
  bin=$(docker run --rm -v "$VOL:/q:ro" "$BASE_IMAGE" sh -c \
    'b=/q/install/bin/qemu-system-aarch64; echo "$(sha256sum $b | cut -c1-64) $(date -u -r $b +%FT%TZ)"')
fi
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
qemu_binary_from=$from
reference=docs/p3-reference.md, out/p3/a/${MODEL_NOTE:+
$MODEL_NOTE}"
case "${1:-}" in
  --write) printf '%s\n' "$text" > "$Q/MODEL_VERSION"; cat "$Q/MODEL_VERSION" ;;
  --check)
    [ -f "$Q/MODEL_VERSION" ] || { echo "no qemu/MODEL_VERSION"; exit 1; }
    want_tree=$(sed -n 's/^overlay_tree_sha256=//p' "$Q/MODEL_VERSION")
    want_bin=$(sed -n 's/^qemu_binary_sha256=//p' "$Q/MODEL_VERSION")
    want_from=$(sed -n 's/^qemu_binary_from=//p' "$Q/MODEL_VERSION")
    [ -n "$want_from" ] || want_from="volume:$(sed -n 's/^qemu_volume=//p' "$Q/MODEL_VERSION")"   # older files
    ok=1
    [ "$tree" = "$want_tree" ] || { echo "overlay tree differs: $tree != $want_tree"; ok=0; }
    if [ "$from" = "$want_from" ]; then
      [ "$bsha" = "$want_bin" ] || { echo "binary of $from differs: $bsha != $want_bin"; ok=0; }
      [ $ok = 1 ] && echo "MODEL_VERSION matches (tree $tree, binary $bsha from $from)"
    else
      [ $ok = 1 ] && echo "MODEL_VERSION matches (tree $tree); binary not compared: recorded from $want_from, this check reads $from"
    fi
    [ $ok = 1 ] ;;
  *) printf '%s\n' "$text" ;;
esac
