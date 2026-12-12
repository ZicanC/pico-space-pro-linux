#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# build.sh - build the DFS reference decoder for the host and run its tests
# (stage B16, docs/b16-dfs-decoder.md).
#
#   userspace/dfs/build.sh [build|test|all]    default: all
#
# The decoder is plain C99 with no dependency beyond libc, built in the stage B
# base image (so the result does not depend on the host's compiler) and run
# there as well. Output: out/b16/psl-dfs-decode, logs/b16-dfs-*.log.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../.." && pwd)"
export OUT_DIR="$S/out/b16"
export PSL_ENV_SH="$S/env.sh"
# shellcheck source=../../env.sh
source "$S/env.sh"

B16=$S/out/b16
LOGP=$LOG_DIR/b16-dfs
mkdir -p "$B16"

say() { printf '[b16] %s\n' "$*"; }

cmd_build() {
  ensure_base_image
  say "building psl-dfs-decode (C99, -Wall -Wextra -Werror)"
  drun -e SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-1700000000}" -- bash -c '
    set -euo pipefail
    cd /stageb
    mkdir -p out/b16
    gcc -O2 -std=c99 -Wall -Wextra -Werror -pedantic \
        -o out/b16/psl-dfs-decode.tmp \
        userspace/dfs/psl-dfs-decode.c userspace/dfs/psl-dfs.c \
        userspace/dfs/psl-dfs-params.c userspace/dfs/psl-dfs-carrier.c \
        userspace/dfs/psl-dfs-meta.c userspace/dfs/psl-dfs-unfold.c -lm
    mv out/b16/psl-dfs-decode.tmp out/b16/psl-dfs-decode
    echo "sha256 $(sha256sum out/b16/psl-dfs-decode | cut -c1-16)  size $(stat -c%s out/b16/psl-dfs-decode)"
  ' > "$LOGP-build.log" 2>&1 || { tail -30 "$LOGP-build.log"; die "build failed, see $LOGP-build.log"; }
  grep -a '^sha256' "$LOGP-build.log" | sed 's/^/[b16] /'
}

cmd_test() {
  [ -x "$B16/psl-dfs-decode" ] || die "no out/b16/psl-dfs-decode: build first"
  ensure_base_image
  say "pattern generator self-test + decoder self-test"
  drun -- bash -c '
    set -uo pipefail
    cd /stageb
    rc=0
    echo "=== userspace/tools/dfs-patterns.py selftest"
    python3 userspace/tools/dfs-patterns.py selftest || rc=1
    echo
    echo "=== userspace/dfs/selftest.py"
    python3 userspace/dfs/selftest.py --bin out/b16/psl-dfs-decode || rc=1
    exit $rc
  ' > "$LOGP-test.log" 2>&1
  rc=$?
  grep -aE '^(ok|not ok|# |== )' "$LOGP-test.log" | sed 's/^/  /' | tail -80
  if [ $rc -ne 0 ]; then
    say "FAIL: see $LOGP-test.log"
    return 1
  fi
  say "parameter state of params/vivian-side.params (every value must name"
  say "its record section or be marked as an assumption):"
  drun -- /stageb/out/b16/psl-dfs-decode --params \
      /stageb/userspace/dfs/params/vivian-side.params --dump 2>&1 |
    tail -4 | sed 's/^/  /'
  say "dfs selftest PASS"
}

case "${1:-all}" in
  build) cmd_build ;;
  test)  cmd_test ;;
  all)   cmd_build && cmd_test ;;
  *)     die "usage: userspace/dfs/build.sh [build|test|all]" ;;
esac
