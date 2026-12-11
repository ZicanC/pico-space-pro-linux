#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# build-p3-payload.sh - assemble the P3 reference payload "cli-ref" (owner ref-a):
#   out/p3/a/payload/cli-ref = frozen userspace cli payload (out/p3/a/payload/cli: common.sh,
#   copro-cli, test_host) + run.sh = qemu/test/p3/payload-cli-ref.sh + bin/p3-simctl
#   (qemu/test/p3/p3-simctl.c, static, linked against pico-copro WITHOUT the 0001/0002
#   proposals: out/userspace/build/pico-copro-p0/libpicocopro.a).
# Prerequisite: out/p3/a/payload/cli (snapshot of out/userspace/payload/cli, see
# docs/p3-reference.md). Log: logs/p3-ref-a-build-payload.log
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../../env.sh"
P=$OUT_DIR/p3/a/payload
[ -f "$P/cli/run.sh" ] || die "missing $P/cli (snapshot of out/userspace/payload/cli)"
LIBA=$OUT_DIR/userspace/build/pico-copro-p0/libpicocopro.a
[ -f "$LIBA" ] || die "missing $LIBA (userspace/build.sh)"
rm -rf "$P/cli-ref"
cp -a "$P/cli" "$P/cli-ref"
cp "$HERE/payload-cli-ref.sh" "$P/cli-ref/run.sh"
chmod 755 "$P/cli-ref/run.sh"
{
  echo "# build-p3-payload.sh $(date -u +%FT%TZ)"
  echo "# libpicocopro.a sha256 $(shasum -a 256 "$LIBA" | cut -c1-64)"
  drun -- bash -c '
    set -e
    gcc -static -O2 -Wall -Wextra -Werror -I/stageb/userspace/pico-copro/include \
      -o /stageb/out/p3/a/payload/cli-ref/bin/p3-simctl /stageb/qemu/test/p3/p3-simctl.c \
      /stageb/out/userspace/build/pico-copro-p0/libpicocopro.a -lpthread
    file /stageb/out/p3/a/payload/cli-ref/bin/p3-simctl
    sha256sum /stageb/out/p3/a/payload/cli-ref/bin/p3-simctl'
  (cd "$P/cli-ref" && find . -type f | LC_ALL=C sort | xargs shasum -a 256)
} 2>&1 | tee "$LOG_DIR/p3-ref-a-build-payload.log"
