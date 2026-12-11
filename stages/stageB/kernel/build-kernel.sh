#!/usr/bin/env bash
# Build the stage B test kernel: mainline Linux 6.12.58 for arm64 with clang-19/lld-19
# (kCFI, shadow call stack), configured to mirror the stock GKI for the subsystems the
# co-processor drivers touch. Source and objects live in the docker volume psl-stageb-kbuild;
# artefacts go to out/kernel/<variant>/, the log to logs/kernel-build-<variant>.log.
#
#   build-kernel.sh [base|debug]           build (skipped when nothing changed)
#   build-kernel.sh [base|debug] config    only generate and assert the .config
#                                          (-> out/kernel/<variant>/config.candidate)
#
# Environment: KERNEL_JOBS (default 4)  FORCE=1 (rebuild anyway)
#              KEEP_OBJECTS=1 (do not prune the O= directory after the build)
source "$(dirname "$0")/../env.sh"

VARIANT=${1:-base}
MODE=${2:-all}
case "$VARIANT" in base|debug) ;; *) die "usage: $0 [base|debug] [config]";; esac
case "$MODE" in all|config) ;; *) die "usage: $0 [base|debug] [config]";; esac
: "${KERNEL_JOBS:=4}"
VOLUME=psl-stageb-kbuild
NAME=psl-stageb-kbuild-$VARIANT          # container name doubles as a lock per variant

ensure_base_image
docker volume inspect "$VOLUME" >/dev/null 2>&1 || docker volume create "$VOLUME" >/dev/null
if docker ps --format '{{.Names}}' | grep -qx "$NAME"; then
  die "container $NAME is already running (a build of this variant is in progress)"
fi
docker rm "$NAME" >/dev/null 2>&1 || true

mkdir -p "$OUT_DIR/kernel/$VARIANT"
RUNLOG="$LOG_DIR/kernel-build-$VARIANT-last-run.log"
STAGEA_FRAGMENT="$PSL_WORK/stageA/kernel-test/gki-like.fragment"
extra=()
[ ! -f "$STAGEA_FRAGMENT" ] || extra+=(-v "$STAGEA_FRAGMENT:/stagea-gki-like.fragment:ro" -e STAGEA_FRAGMENT=/stagea-gki-like.fragment)

log "kernel build: variant=$VARIANT mode=$MODE jobs=$KERNEL_JOBS (log: $RUNLOG)"
set +e
drun --name "$NAME" --cpus "$KERNEL_JOBS" -v "$VOLUME:/kbuild" \
     -e KERNEL_JOBS="$KERNEL_JOBS" -e FORCE="${FORCE:-0}" -e KEEP_OBJECTS="${KEEP_OBJECTS:-0}" \
     ${extra[@]+"${extra[@]}"} \
     -- /stageb/kernel/in-container-build.sh "$VARIANT" "$MODE" 2>&1 |
  tee "$RUNLOG" | grep --line-buffered -E '^\[[0-9:]+\] |error:|Error |warning:'
rc=${PIPESTATUS[0]}
set -e

# Keep the log of the last real build as evidence; other runs (config only, up to date,
# failures) stay in the -last-run log.
if grep -q '^\[[0-9:]*\] BUILD-DONE ' "$RUNLOG"; then
  cp "$RUNLOG" "$LOG_DIR/kernel-build-$VARIANT.log"
fi
[ "$rc" -eq 0 ] || die "kernel build failed (exit $rc), see $RUNLOG"
log "kernel build: OK ($(tail -n1 "$RUNLOG" | sed 's/^\[[0-9:]*\] //'))"
