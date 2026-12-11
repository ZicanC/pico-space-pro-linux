#!/bin/sh
# 在 arm64 Debian 容器内运行命令；/src 挂载 work/ 目录（只读），构建目录在容器卷 monado-pico-build。
# 用法: docker/run.sh <命令...>
set -e
HERE="$(cd "$(dirname "$0")/../.." && pwd)"      # = work/
: "${DOCKER_CONFIG:=$(mktemp -d)}"; [ -f "$DOCKER_CONFIG/config.json" ] || echo '{}' > "$DOCKER_CONFIG/config.json"
export DOCKER_CONFIG
# EXTRA_DOCKER_ARGS: optional extra arguments, e.g. a read-only DDC table mount for run-tests.sh.
# shellcheck disable=SC2086
exec docker run --rm --platform linux/arm64 \
  -v "$HERE":/src:ro -v monado-pico-build:/build ${EXTRA_DOCKER_ARGS:-} \
  -w /build monado-pico-build "$@"
