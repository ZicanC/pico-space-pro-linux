#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
# Build the smoke-test modules A and B and the userspace test program into out/modbuild/test/.
# Log: logs/p0-modbuild-build-test.log
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../../env.sh
source "$HERE/../../../env.sh"
O=$OUT_DIR/modbuild/test
L=$LOG_DIR/p0-modbuild-build-test.log
{
  echo "# build-test.sh $(date -u +%FT%TZ)"
  "$HERE/../build-ext-module.sh" --include "$HERE/include" "$HERE/mod_a" "$O/mod_a"
  "$HERE/../build-ext-module.sh" --include "$HERE/include" --extra-symbols "$O/mod_a/Module.symvers" \
    "$HERE/mod_b" "$O/mod_b"
  mkdir -p "$O/user"
  drun -- gcc -static -O2 -Wall -Wextra -I/stageb/stock/modbuild/test/include \
    -o /stageb/out/modbuild/test/user/psl_test_user /stageb/stock/modbuild/test/user/psl_test_user.c
  drun -- file /stageb/out/modbuild/test/user/psl_test_user
} 2>&1 | tee "$L"
