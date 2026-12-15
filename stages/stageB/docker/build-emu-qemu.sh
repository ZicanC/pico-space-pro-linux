#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# build-emu-qemu.sh - build the devtools emulator image psl-emu-vivian-qemu:1 (stage B10).
#
# Same upstream tarball (cache/qemu, qemu/VERSION) and the same vivian overlay as the frozen
# P3 model, but configured for the devtools guest: slirp (-netdev user + hostfwd), virtfs/9p
# (-fsdev local / -virtfs) and VNC (so -display none + HMP screendump and -vnc both work).
# The result is therefore a DIFFERENT binary than qemu/MODEL_VERSION's - on purpose; it must
# never be used as a P3 reference binary.
#
#   docker/build-emu-qemu.sh [--keep-volume]
#
# Tags: psl-emu-vivian-qemu:1 always moves to the newest build. Each build ALSO gets an
# immutable tag psl-emu-vivian-qemu:<model build_id, ':' -> '-'>-<binary sha256 prefix>; pin that one
# (or the image id both are printed with) in a test run, so a rebuild by someone else
# cannot change the model under you.
#
# What it does (idempotent, reproducible):
#   1. builder image psl-stageb-devq-builder:1 (psl-stageb-base:1 + libslirp/libcap-ng/libattr dev)
#   2. QEMU build in the TEMPORARY docker volume psl-stageb-qemu-devq (never the frozen
#      psl-stageb-qemu), through qemu/build-qemu.sh with QEMU_CONFIGURE_EXTRA
#   3. copies only the install prefix out of that volume into a temporary build context
#   4. docker build -f docker/Dockerfile.emu-qemu -> psl-emu-vivian-qemu:1 (labels record the
#      model build_id, this binary's sha256 and the frozen P3 binary's sha256)
#   5. deletes the temporary volume (unless --keep-volume) and the build context
#
# Verification of the built image: docker/verify-emu-qemu.sh
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Docker-backend script: its subject is the psl-emu-vivian-qemu Docker image (psl emu --runner docker, CI),
# so running it is the explicit Docker opt-in that stages/stageB/env.sh asks for (M5.8).
export PSL_STAGEB_RUNNER=docker
# shellcheck source=../env.sh
source "$HERE/../env.sh"
source "$STAGEB_DIR/qemu/VERSION"

IMAGE=${EMU_QEMU_IMAGE:-psl-emu-vivian-qemu:1}
BUILDER=psl-stageb-devq-builder:1
VOL=psl-stageb-qemu-devq
KEEP=0
[ "${1:-}" = --keep-volume ] && KEEP=1

# Enabled on top of qemu/in-container-build.sh's minimal feature set (--without-default-features):
#   slirp  -> -netdev user,hostfwd=...     (psl's SSH path)
#   virtfs -> -fsdev local / -virtfs       (psl's /mnt/host 9p share; needs libcap-ng + libattr)
#   vnc    -> -display vnc / -vnc, and the HMP screendump of virtio-gpu-pci output
#   pixman -> required by vnc (an "auto" feature that --without-default-features turned off)
# gtk/sdl/opengl stay off (headless host, no X in the container).
CONFIGURE_EXTRA=${EMU_QEMU_CONFIGURE_EXTRA:-"--enable-slirp --enable-virtfs --enable-attr --enable-vnc --enable-pixman"}

cleanup() { [ -n "${CTX:-}" ] && rm -rf "$CTX"; return 0; }   # keep the script's own exit status
trap cleanup EXIT

log "1/5 构建器镜像 $BUILDER"
if ! docker image inspect "$BUILDER" >/dev/null 2>&1; then
  ensure_base_image
  docker build --platform "$DOCKER_PLATFORM" -t "$BUILDER" \
    -f "$STAGEB_DIR/docker/Dockerfile.devq-builder" "$STAGEB_DIR/docker"
fi

log "2/5 在临时 volume $VOL 里构建 QEMU（configure 追加: ${CONFIGURE_EXTRA}）"
BASE_IMAGE="$BUILDER" QEMU_VOLUME="$VOL" QEMU_CONFIGURE_EXTRA="$CONFIGURE_EXTRA" \
  QEMU_BUILD_LOG="$LOG_DIR/b10-devq-qemu-build.log" bash "$STAGEB_DIR/qemu/build-qemu.sh"

log "3/5 导出 install 前缀"
CTX=$(mktemp -d "${TMPDIR:-/tmp}/psl-devq-ctx.XXXXXX")
mkdir -p "$CTX/prefix"
docker run --rm --platform "$DOCKER_PLATFORM" -v "$VOL:/q:ro" -v "$CTX:/ctx" "$BUILDER" \
  bash -c 'cp -a /q/install/. /ctx/prefix/ && chmod -R a+rX /ctx/prefix'
BIN_SHA=$(shasum -a 256 "$CTX/prefix/bin/qemu-system-aarch64" | cut -c1-64)
OVL_SHA=$(cd "$STAGEB_DIR/qemu/overlay" && find . -type f | LC_ALL=C sort | xargs shasum -a 256 | shasum -a 256 | cut -c1-64)
BUILD_ID=$(sed -n 's/^build_id=//p' "$STAGEB_DIR/qemu/MODEL_VERSION")
FROZEN=$(sed -n 's/^qemu_binary_sha256=//p' "$STAGEB_DIR/qemu/MODEL_VERSION")
[ "$BIN_SHA" != "$FROZEN" ] || log "注意：二进制与冻结的 P3 二进制相同（预期不同）"

log "4/5 打包镜像 ${IMAGE}（binary ${BIN_SHA}）"
docker build --platform "$DOCKER_PLATFORM" -t "$IMAGE" \
  -f "$STAGEB_DIR/docker/Dockerfile.emu-qemu" \
  --build-arg "BUILD_ID=$BUILD_ID" --build-arg "BINARY_SHA256=$BIN_SHA" \
  --build-arg "OVERLAY_SHA256=$OVL_SHA" --build-arg "FROZEN_BINARY_SHA256=$FROZEN" \
  --build-arg "QEMU_RELEASE=$QEMU_VERSION" "$CTX"

# An immutable tag beside the moving :1 - B18g hit the image being rebuilt
# under it mid-run (the id changed three times), so a test run can now pin
# one. build_id alone is not enough: two rebuilds of one freeze differ if the
# binary does, hence the binary's sha256 prefix as well.
# A docker tag may only hold [A-Za-z0-9_.-], and build_id carries an ISO
# timestamp with colons, so the id is spelled with those replaced by '-'.
TAG_ID=$(printf '%s' "$BUILD_ID" | tr -c 'A-Za-z0-9_.-' '-')
PINNED="${IMAGE%%:*}:${TAG_ID}-${BIN_SHA:0:12}"
PREV=$(docker image inspect -f '{{.Id}}' "$PINNED" 2>/dev/null || true)
IMG_ID=$(docker image inspect -f '{{.Id}}' "$IMAGE")
if [ -n "$PREV" ] && [ "$PREV" != "$IMG_ID" ]; then
  log "注意：${PINNED} 本来指向 ${PREV}，和这次构建的 ${IMG_ID} 不同（同一 build_id 和同一二进制，但镜像内容变了，比如基础镜像更新）；标签已指向新的"
fi
docker tag "$IMAGE" "$PINNED"
log "不可变标签：$PINNED"
log "镜像号：${IMG_ID}（:1 指向最新，汇报时请引用不可变标签或镜像号）"

log "5/5 清理"
rm -rf "$CTX"; CTX=
if [ "$KEEP" = 0 ]; then
  docker volume rm "$VOL" >/dev/null
  log "已删除临时 volume ${VOL}（冻结的 psl-stageb-qemu 未动）"
else
  log "保留临时 volume ${VOL}（增量重建用；删除: docker volume rm ${VOL}）"
fi
log "完成：${IMAGE}（也是 ${PINNED}，镜像号 ${IMG_ID}），二进制 /opt/vivian-qemu/bin/qemu-system-aarch64（${BIN_SHA}）"
log "验证：docker/verify-emu-qemu.sh"
