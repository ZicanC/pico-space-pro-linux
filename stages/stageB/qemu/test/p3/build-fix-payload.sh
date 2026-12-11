#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# build-fix-payload.sh - P3 fix phase (key: fix): refresh the shared P3 payload snapshot
# out/p3/a/payload (used by configurations a, b and c alike) after the fixes of docs/p3-fixes.md.
#   1. driver-native (difftest/native/driver-native.c, step 15 reads the data after
#      offline -> online, fix V11) rebuilt in all three variants into out/p3/fix/native/:
#      static (libpicocopro.a of out/userspace/build/pico-copro-p0, PICO_PATCHES=0), dl, bionic
#      (stock runtime APEX bionic libc/libdl, build time only, read-only mount);
#      copied into scenario/bin, scenario-vendor/bin and scenario-vendor/bionic/system/bin;
#      the bionic MANIFEST lines of driver-native-bionic are updated.
#   2. payload abi-lr19 = abi-common + 'ulimit -n 4096' (fix V2: lr19 needs more than 1024 fds,
#      it creates 1024 endpoints); used with psl.ut.abi=--exhaustive. abi-disruptive is the
#      abi-common payload with psl.ut.abi=--disruptive (no own payload).
#   3. payload scenario-vendor-sysext rebuilt from the new scenario-vendor (build-sysext-payload.sh,
#      fix V13);
#   4. manifests: out/p3/a/payload.sha256 (whole snapshot), payload-abi-common.sha256,
#      payload-abi-lr19.sha256 (+ payload-scenario-vendor-sysext.sha256 by step 3).
# Log: logs/p3-fix-build-payload.log
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../../env.sh"
P=$OUT_DIR/p3/a/payload
N=$OUT_DIR/p3/fix/native
APEX=${PSL_APEX_DIR:-/Volumes/psl-casefs/$PSL_FW_VERSION/apex/com.android.runtime}
[ -f "$APEX/lib64/bionic/libc.so" ] || die "runtime APEX not found: $APEX"
[ -f "$OUT_DIR/userspace/build/pico-copro-p0/libpicocopro.a" ] || die "missing pico-copro-p0 build"
LOG=$LOG_DIR/p3-fix-build-payload.log
{
  echo "# build-fix-payload.sh $(date -u +%FT%TZ)"
  echo "# driver-native.c sha256 $(shasum -a 256 "$STAGEB_DIR/difftest/native/driver-native.c" | cut -c1-64)"
  echo "# libpicocopro.a sha256 $(shasum -a 256 "$OUT_DIR/userspace/build/pico-copro-p0/libpicocopro.a" | cut -c1-64)"
  rm -rf "$N"; mkdir -p "$N"
  drun -v "$(dirname "$APEX"):/apex:ro" -- bash -c '
    set -e
    make -s -C /stageb/difftest/native OUT=/stageb/out/p3/fix/native PICO=/stageb/out/userspace/build/pico-copro-p0 static dl
    make -s -C /stageb/difftest/native OUT=/stageb/out/p3/fix/native BIONIC_RT=/apex/com.android.runtime/lib64/bionic bionic
    cd /stageb/out/p3/fix/native && sha256sum driver-native-static driver-native-dl driver-native-bionic'
  for d in scenario scenario-vendor; do
    cp "$N/driver-native-static" "$N/driver-native-dl" "$P/$d/bin/"
  done
  cp "$N/driver-native-bionic" "$P/scenario-vendor/bionic/system/bin/driver-native-bionic"
  sz=$(wc -c < "$N/driver-native-bionic" | tr -d ' ')
  sh=$(shasum -a 256 "$N/driver-native-bionic" | cut -c1-16)
  for m in "$P/scenario-vendor/bionic/MANIFEST.txt" "$P/MANIFEST.bionic.txt"; do
    [ -f "$m" ] || continue
    sed -i '' -E "s#^(/system/bin/driver-native-bionic) [0-9]+ [0-9a-f]{16} #\\1 $sz $sh #" "$m"
    grep '^/system/bin/driver-native-bionic ' "$m"
  done
  # abi-lr19 = abi-common + ulimit -n 4096
  rm -rf "$P/abi-lr19"
  cp -a "$P/abi-common" "$P/abi-lr19"
  sed -i '' -e 's#^ut_env "abi-common args=\$EXTRA"#ut_env "abi-lr19 (abi-common + ulimit -n 4096) args=$EXTRA"#' \
    -e 's#^timeout "\$UT_TIMEOUT" /payload/bin/abi-tests#ulimit -n 4096; timeout "$UT_TIMEOUT" /payload/bin/abi-tests#' \
    "$P/abi-lr19/run.sh"
  diff "$P/abi-common/run.sh" "$P/abi-lr19/run.sh" || true
  # scenario-vendor-sysext is a copy of scenario-vendor: rebuild it from the new one (fix V13)
  bash "$HERE/build-sysext-payload.sh"
  (cd "$P" && find . -type f | LC_ALL=C sort | xargs shasum -a 256) > "$OUT_DIR/p3/a/payload.sha256"
  (cd "$P/abi-common" && find . -type f | LC_ALL=C sort | xargs shasum -a 256) > "$OUT_DIR/p3/a/payload-abi-common.sha256"
  (cd "$P/abi-lr19" && find . -type f | LC_ALL=C sort | xargs shasum -a 256) > "$OUT_DIR/p3/a/payload-abi-lr19.sha256"
  echo "# payload.sha256 $(wc -l < "$OUT_DIR/p3/a/payload.sha256" | tr -d ' ') files, sha256 $(shasum -a 256 "$OUT_DIR/p3/a/payload.sha256" | cut -c1-64)"
} 2>&1 | tee "$LOG"
