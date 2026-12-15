#!/usr/bin/env bash
# Build the pinned QEMU release (qemu/VERSION) with the Vivian overlay, inside docker.
# Idempotent and incremental: source, build tree and install prefix live in a docker
# volume (mounted at /qemu-build). See docs/p1-qemu-build.md and docs/p1-interfaces.md.
#
#   build-qemu.sh                    build (default volume and overlay, or as set below)
#   build-qemu.sh clone <volume>     copy src/build/install/state of the default volume
#                                    psl-stageb-qemu into a NEW volume <volume> (name must
#                                    start with psl-stageb-qemu-): a private incremental build
#                                    for one implementer (~400 MB); then build it with
#                                    QEMU_VOLUME=<volume> QEMU_OVERLAY=<your overlay copy>
#   build-qemu.sh drop <volume>      delete such a private volume (never the default one)
#
#   QEMU_VOLUME=psl-stageb-qemu  docker volume holding src/build/install (name must start with
#                                psl-stageb-qemu; run-qemu.sh accepts the same variable)
#   QEMU_OVERLAY=<dir>           overlay tree to sync into the source (default qemu/overlay);
#                                any host path (mounted read-only); patches always come from
#                                qemu/patches
#   QEMU_JOBS=4                  parallel compile jobs (default: JOBS from env.sh, capped at 4,
#                                because several builds share the small Docker VM)
#   QEMU_CONFIGURE_EXTRA="..."   extra ./configure arguments; changing them rebuilds from scratch
#   QEMU_BUILD_LOG=path          log file (default: logs/qemu-build-last.log for the default
#                                volume, logs/qemu-build-last-<volume>.log otherwise)
#   QEMU_CLEAN=1                 wipe source/build/install trees in the volume first
#
# One build per volume at a time (flock inside the volume); different volumes build in
# parallel. "clone" waits (up to 10 min) for a running build of the default volume.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../env.sh
source "$HERE/../env.sh"
# 按 Docker 卷构建的旧脚本（M5.8）：默认只打印原生的做法；PSL_STAGEB_RUNNER=docker（CI）才运行
stageb_docker_gate "python3 qemu/build-qemu-macos.py（同一份 qemu/VERSION 和 overlay，原生构建到 out/macos/qemu-system-aarch64）" \
  "bash qemu/test/p3/model-version.sh --check（核对 qemu/MODEL_VERSION 记的就是这个二进制）"
# shellcheck source=VERSION
source "$HERE/VERSION"

DEFAULT_VOLUME=psl-stageb-qemu
VOLUME="${QEMU_VOLUME:-$DEFAULT_VOLUME}"
case "$VOLUME" in
  "$DEFAULT_VOLUME"|"$DEFAULT_VOLUME"-?*) ;;
  *) die "QEMU_VOLUME 必须是 $DEFAULT_VOLUME 或 $DEFAULT_VOLUME-*（只动本任务的 volume）: $VOLUME" ;;
esac

# ------------------------------------------------------------------ clone / drop
if [ "${1:-}" = clone ]; then
  NEW="${2:-}"
  case "$NEW" in "$DEFAULT_VOLUME"-?*) ;; *) die "用法: build-qemu.sh clone $DEFAULT_VOLUME-<name>（得到: '${NEW}'）" ;; esac
  docker volume inspect "$DEFAULT_VOLUME" >/dev/null 2>&1 || die "没有 ${DEFAULT_VOLUME}：先运行 build-qemu.sh"
  if docker volume inspect "$NEW" >/dev/null 2>&1; then
    die "volume $NEW 已存在（build-qemu.sh drop $NEW 后再 clone，或直接 QEMU_VOLUME=$NEW 增量构建）"
  fi
  ensure_base_image
  docker volume create "$NEW" >/dev/null
  log "clone $DEFAULT_VOLUME -> $NEW"
  # Every volume is mounted at /qemu-build, so the absolute paths inside the meson build
  # tree stay valid in the copy. The shared lock waits for a running build of the source.
  rc=0
  drun --name "psl-stageb-qemu-clone-$$" -v "$DEFAULT_VOLUME:/from:ro" -v "$NEW:/to" -- bash -c '
    set -euo pipefail
    if [ -e /from/.lock ]; then exec 9< /from/.lock; flock -s -w 600 9; fi
    [ -x /from/install/bin/qemu-system-aarch64 ] || { echo "source volume has no build" >&2; exit 1; }
    cp -a /from/src /from/build /from/install /from/state /to/
    : > /to/.lock
    echo "cloned: $(du -sm /to | cut -f1) MB"' || rc=$?
  if [ "$rc" != 0 ]; then
    docker volume rm "$NEW" >/dev/null 2>&1 || true
    die "clone 失败 (rc=$rc)"
  fi
  log "完成：QEMU_VOLUME=$NEW QEMU_OVERLAY=<overlay> qemu/build-qemu.sh；运行：QEMU_VOLUME=$NEW qemu/run-qemu.sh ..."
  exit 0
fi
if [ "${1:-}" = drop ]; then
  OLD="${2:-}"
  case "$OLD" in "$DEFAULT_VOLUME"-?*) ;; *) die "drop 只删除 $DEFAULT_VOLUME-* volume（得到: '${OLD}'）" ;; esac
  docker volume rm "$OLD" >/dev/null
  log "已删除 volume $OLD"
  exit 0
fi
[ $# -eq 0 ] || die "未知参数: $*（用法见文件头）"

# ------------------------------------------------------------------------ build
OVERLAY_HOST="${QEMU_OVERLAY:-$HERE/overlay}"
[ -d "$OVERLAY_HOST" ] || die "QEMU_OVERLAY 不是目录: $OVERLAY_HOST"
OVERLAY_HOST="$(cd "$OVERLAY_HOST" && pwd -P)"
[ -f "$OVERLAY_HOST/hw/misc/vivian/meson.build" ] || die "$OVERLAY_HOST 不像 overlay（缺 hw/misc/vivian/meson.build）"
STAGEB_REAL="$(cd "$STAGEB_DIR" && pwd -P)"
overlay_mount=()
case "$OVERLAY_HOST" in
  "$STAGEB_REAL"/*) OVERLAY_C="/stageb/${OVERLAY_HOST#"$STAGEB_REAL"/}" ;;
  *) OVERLAY_C=/overlay; overlay_mount=(-v "$OVERLAY_HOST:/overlay:ro") ;;
esac

if [ "$VOLUME" = "$DEFAULT_VOLUME" ]; then
  LOG="${QEMU_BUILD_LOG:-$LOG_DIR/qemu-build-last.log}"
else
  LOG="${QEMU_BUILD_LOG:-$LOG_DIR/qemu-build-last-$VOLUME.log}"
fi
# drun passes $JOBS into the container
JOBS="${QEMU_JOBS:-$(( JOBS < 4 ? JOBS : 4 ))}"

ensure_base_image
"$HERE/fetch-qemu.sh"

if ! docker volume inspect "$VOLUME" >/dev/null 2>&1; then
  log "创建 docker volume $VOLUME"
  docker volume create "$VOLUME" >/dev/null
fi

# One build per volume at a time: the lock lives in the volume and dies with the container.
read -r -d '' IN_CONTAINER <<'EOS' || true
set -euo pipefail
exec 9> /qemu-build/.lock
flock -n 9 || { echo "ERROR: another build is using the $VOLUME volume" >&2; exit 75; }
if [ "${QEMU_CLEAN:-0}" = 1 ]; then
  rm -rf /qemu-build/src /qemu-build/build /qemu-build/install /qemu-build/state /qemu-build/stage
fi
echo "[$(date -u +%H:%M:%S)] JOBS=$JOBS volume=$VOLUME overlay=$OVERLAY"
exec bash /stageb/qemu/in-container-build.sh
EOS

log "构建 qemu-$QEMU_VERSION (volume $VOLUME, overlay $OVERLAY_HOST, JOBS=$JOBS, 日志 $LOG)"
rc=0
drun --name "psl-stageb-qemu-build-$$" \
     -v "$VOLUME:/qemu-build" ${overlay_mount[@]+"${overlay_mount[@]}"} \
     -e QEMU_VERSION="$QEMU_VERSION" -e QEMU_SHA256="$QEMU_SHA256" \
     -e QEMU_CONFIGURE_EXTRA="${QEMU_CONFIGURE_EXTRA:-}" -e QEMU_CLEAN="${QEMU_CLEAN:-0}" \
     -e VOLUME="$VOLUME" -e OVERLAY="$OVERLAY_C" \
     -- bash -c "$IN_CONTAINER" > "$LOG" 2>&1 || rc=$?

# keep the terminal short: the full output is in the log
grep -E '^\[[0-9:]+\] |^QEMU emulator|^name "vivian-ep"' "$LOG" >&2 || true
[ "$rc" = 0 ] || { tail -n 40 "$LOG" >&2; die "构建失败 (rc=$rc)，完整日志: $LOG"; }
log "完成：$VOLUME:/qemu-build/install/bin/qemu-system-aarch64（用 QEMU_VOLUME=$VOLUME qemu/run-qemu.sh 运行）"
