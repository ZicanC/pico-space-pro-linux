#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# build.sh - O-1 diagnostics (docs/p3-fixes.md "O-1 跟进"): build the diagnostic abi-tests copy
# and the diagnostic payloads used to establish the cause of the debug-kernel lr18 failure.
#
#   userspace/abi-tests/o1diag/build.sh [BASE.c]
#
# BASE.c (default out/p3/o1/abi-tests.c.orig = the frozen pre-fix abi-tests.c, sha256 71939f69...)
#   -> out/p3/o1/diag/abi-tests-o1diag.c (make-o1diag.py) -> out/p3/o1/diag/bin/abi-tests-o1diag
#      (psl-stageb-base:1, same flags as userspace/build.sh: gcc -static -O2 -g -std=gnu11 -Wall
#      -Wextra -Werror)
#   -> out/p3/o1/diag/payload/   = out/p3/a/payload/abi-common with bin/abi-tests replaced by the
#      diagnostic binary (run.sh, common.sh, p3-simctl unchanged); the --o1* options are passed
#      through psl.ut.abi on the kernel command line (run-b.sh --append)
#   -> out/p3/o1/diag/payload-strace/  = the same + strace and its glibc runtime (out/userspace),
#      run.sh runs abi-tests under 'strace -f -tt' and prints the LiteRPC-related lines
# Diagnostic only: nothing here is part of the P3 matrix or of the frozen payload snapshot.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=../../../env.sh
source "$S/env.sh"
BASE=${1:-$OUT_DIR/p3/o1/abi-tests.c.orig}
D=$OUT_DIR/p3/o1/diag
mkdir -p "$D/bin"
python3 -I "$HERE/make-o1diag.py" "$BASE" "$D/abi-tests-o1diag.c"
ensure_base_image
drun -- bash -c 'gcc -static -O2 -g -std=gnu11 -Wall -Wextra -Werror -o /stageb/out/p3/o1/diag/bin/abi-tests-o1diag /stageb/out/p3/o1/diag/abi-tests-o1diag.c && file /stageb/out/p3/o1/diag/bin/abi-tests-o1diag'
src=$OUT_DIR/p3/a/payload/abi-common
rm -rf "$D/payload" "$D/payload-strace"
cp -a "$src" "$D/payload"
install -m 0755 "$D/bin/abi-tests-o1diag" "$D/payload/bin/abi-tests"
cp -a "$D/payload" "$D/payload-strace"
install -m 0755 "$OUT_DIR/userspace/bin/strace" "$D/payload-strace/bin/strace"
cp -a "$OUT_DIR/userspace/lib" "$D/payload-strace/lib"
cat > "$D/payload-strace/run.sh" <<'EOF'
#!/bin/sh
# O-1 diagnostic payload: abi-common's run.sh with abi-tests under strace (not a P3 payload)
. /payload/common.sh
EXTRA=$(ut_arg psl.ut.abi "" | tr ',' ' ')
ut_env "abi-common-strace args=$EXTRA"
echo "abi: running: strace -f -tt abi-tests --wait $UT_WAIT --no-traps $EXTRA"
# shellcheck disable=SC2086
timeout "$UT_TIMEOUT" psl-dynrun /payload/bin/strace -f -tt -e trace=openat,mknodat,ioctl,unlinkat,execve,kill \
  -o "$UT_TMP/strace.txt" /payload/bin/abi-tests --wait "$UT_WAIT" --no-traps $EXTRA > "$UT_TMP/abi.tap" 2> "$UT_TMP/abi.err"
rc=$?
echo "rc=$rc" > "$UT_TMP/rc.txt"
echo "abi: exit status $rc ($(grep -c '^ok ' "$UT_TMP/abi.tap") ok, $(grep -c '^not ok ' "$UT_TMP/abi.tap") not ok, $(grep -c '# SKIP' "$UT_TMP/abi.tap") skip)"
grep -E 'literpc|pci/(rescan|devices/.*/remove)|psl_vivian/stall|/tmp/o1node' "$UT_TMP/strace.txt" > "$UT_TMP/strace.lr" || true
ut_section ABI-TAP "$UT_TMP/abi.tap"
ut_section ABI-STDERR "$UT_TMP/abi.err"
ut_section ABI-RC "$UT_TMP/rc.txt"
ut_section ABI-STRACE-LR "$UT_TMP/strace.lr"
exit "$rc"
EOF
chmod 0755 "$D/payload-strace/run.sh"
(cd "$D/payload" && find . -type f | LC_ALL=C sort | xargs shasum -a 256) > "$D/payload.sha256"
(cd "$D/payload-strace" && find . -type f | LC_ALL=C sort | xargs shasum -a 256) > "$D/payload-strace.sha256"
log "o1diag: $(shasum -a 256 "$D/bin/abi-tests-o1diag" | cut -c1-16) -> ${D#"$S"/}/payload{,-strace}"
