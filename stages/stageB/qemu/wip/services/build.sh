#!/usr/bin/env bash
# Private SERVICES-layer build: qemu/wip/services/overlay on volume psl-stageb-qemu-services.
# Usage: qemu/wip/services/build.sh [log-name]   (log under logs/, default qemu-build-last-<vol>.log)
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STAGEB="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=../../../env.sh
source "$STAGEB/env.sh"
export QEMU_VOLUME=psl-stageb-qemu-services
export QEMU_OVERLAY="$HERE/overlay"
[ -n "${1:-}" ] && export QEMU_BUILD_LOG="$LOG_DIR/$1"
exec "$STAGEB/qemu/build-qemu.sh"
