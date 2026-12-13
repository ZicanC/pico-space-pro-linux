#!/bin/bash
# SPDX-License-Identifier: MIT
#
# b16-dfs-job.sh - "userspace/dfs/build.sh" inside the Builder VM (M5.9). Started by build.sh
# through "psl builder job"; not by hand.
#
#   b16-dfs-job.sh build|test|all
#
# build: compiles the DFS reference decoder with the Builder VM's gcc (Arch Linux ARM), static,
#        straight into $PSL_OUT; the host collects it into out/b16/. Static because displaytest
#        runs it inside the device VM (native runner): a binary linked against the build
#        machine's glibc need not start there. The docker path built a dynamic one in the stage B
#        image, so the bytes differ.
# test:  the pattern generator self-test and the decoder self-test, against the binary just built
#        (all) or the one already in out/b16/ (test).
set -euo pipefail
: "${PSL_OUT:?run by psl builder job}"
SRC=/psl/src/stageb-qemu
export SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-1700000000}"
mode=${1:-all}
bin=$SRC/out/b16/psl-dfs-decode

if [ "$mode" = build ] || [ "$mode" = all ]; then
  gcc -static -O2 -std=c99 -Wall -Wextra -Werror -pedantic \
      -o "$PSL_OUT/psl-dfs-decode" \
      "$SRC/userspace/dfs/psl-dfs-decode.c" "$SRC/userspace/dfs/psl-dfs.c" \
      "$SRC/userspace/dfs/psl-dfs-params.c" "$SRC/userspace/dfs/psl-dfs-carrier.c" \
      "$SRC/userspace/dfs/psl-dfs-meta.c" "$SRC/userspace/dfs/psl-dfs-unfold.c" -lm
  echo "sha256 $(sha256sum "$PSL_OUT/psl-dfs-decode" | cut -c1-16)  size $(stat -c%s "$PSL_OUT/psl-dfs-decode")  out/b16/psl-dfs-decode"
  bin=$PSL_OUT/psl-dfs-decode
fi

if [ "$mode" = test ] || [ "$mode" = all ]; then
  [ -x "$bin" ] || { echo "no $bin: build first" >&2; exit 1; }
  cd "$SRC"
  rc=0
  echo "=== userspace/tools/dfs-patterns.py selftest"
  python3 userspace/tools/dfs-patterns.py selftest || rc=1
  echo
  echo "=== userspace/dfs/selftest.py"
  # the B15 sample generator is in the local research notes (WORK/re, /re in the docker path); the
  # self-test only knows the repo-relative and /re locations, so generate the samples here and pass them
  samples=()
  if [ -f /psl/src/re/b15/vivian_dfs_samples.py ]; then
    s=$(mktemp -d)
    python3 /psl/src/re/b15/vivian_dfs_samples.py --out "$s/b15s" > /dev/null
    samples=(--samples "$s/b15s")
  fi
  python3 userspace/dfs/selftest.py --bin "$bin" "${samples[@]}" || rc=1
  echo
  echo "=== parameter state of params/vivian-side.params"
  "$bin" --params userspace/dfs/params/vivian-side.params --dump 2>&1 | tail -4
  exit $rc
fi
