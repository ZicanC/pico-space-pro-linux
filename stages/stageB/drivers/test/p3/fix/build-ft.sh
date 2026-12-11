#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
# build-ft.sh - static fault/fix helper out/p3/fix/bin/ft from drivers/test/p3/fix/src/ft.c.
set -euo pipefail
S="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
source "$S/env.sh"
mkdir -p "$S/out/p3/fix/bin"
drun -- gcc -static -O2 -std=gnu11 -Wall -Wextra -Werror -o /stageb/out/p3/fix/bin/ft \
	/stageb/drivers/test/p3/fix/src/ft.c
sha256sum "$S/out/p3/fix/bin/ft" 2>/dev/null || shasum -a 256 "$S/out/p3/fix/bin/ft"
