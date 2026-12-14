#!/bin/bash
# difftest.sh - run the vendor-vs-pico-copro differential test (host side, macOS or Linux).
# Needs Docker (arm64) and the extracted SpaceOS partitions + runtime APEX.
# Still Docker-only (2026-12-14): the partitions (~14 GB, outside the build copy) are not visible to the
# Builder VM, the bionic side needs clang + lld (not in the SDK root), and the glibc side must run at
# /data/copro-driver (the path is part of the transcript). See README.md.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$(dirname "$HERE")"
FW="${PSL_FW:-/Volumes/psl-casefs/6.3.1-b19307}"
CFG="${DOCKER_CONFIG_DIR:-${TMPDIR:-/tmp}/psl-dockercfg}"
mkdir -p "$HERE/out" "$CFG"
[ -f "$CFG/config.json" ] || echo '{}' > "$CFG/config.json"   # no credential helper / keychain prompt
(cd "$SRC" && make -s clean)
DOCKER_CONFIG="$CFG" docker run --rm --privileged --platform linux/arm64 \
  -v "$SRC":/src:ro -v "$HERE/out":/out \
  -v "$FW/fs/system/system":/r/system:ro -v "$FW/fs/vendor":/r/vendor:ro -v "$FW/fs/system_ext":/r/system_ext:ro \
  -v "$FW/apex/com.android.runtime":/r/apex/com.android.runtime:ro debian:bookworm bash -c '
apt-get update -qq >/dev/null && apt-get install -y -qq --no-install-recommends gcc clang lld make libc6-dev >/dev/null 2>&1
bash /src/difftest/run.sh'
