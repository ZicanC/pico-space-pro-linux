#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# build-in-container.sh - body of userspace/build.sh; runs inside psl-stageb-base:1
# (Debian trixie arm64, gcc 14, clang 19, glibc 2.41) with S mounted at /stageb.
# Environment: PICO_PATCHES=0|1 (which pico-copro build is installed), UT_SELFTEST=0|1.
set -euo pipefail
S=/stageb
OUT=$S/out/userspace
U=$S/userspace
N=$S/difftest/native
PATCHES=${PICO_PATCHES:-0}
SELFTEST=${UT_SELFTEST:-1}
FAILS=0

step() { printf '\n=== %s\n' "$*"; }
fail() { echo "FAIL: $*"; FAILS=$((FAILS + 1)); }
ok() { echo "ok: $*"; }

step "tools"
uname -m
gcc --version | sed -n 1p
clang-19 --version | sed -n 1p
ldd --version | sed -n 1p
strace -V | sed -n 1p
python3 --version
echo "PICO_PATCHES=$PATCHES UT_SELFTEST=$SELFTEST"

rm -rf "$OUT/build" "$OUT/bin" "$OUT/lib" "$OUT/payload" "$OUT/selftest"
mkdir -p "$OUT/build" "$OUT/bin" "$OUT/lib" "$OUT/payload" "$OUT/selftest"

# ---------------------------------------------------------------------------------------
# pico-copro: baseline (p0) and patched (p1); unchanged Makefile
# ---------------------------------------------------------------------------------------
for p in 0 1; do
  st=$OUT/build/pico-copro-p$p
  step "pico-copro p$p: stage"
  cp -a "$U/pico-copro/." "$st/"
  if [ "$p" = 1 ]; then
    for f in "$U"/pico-copro-patches/*.patch; do
      echo "apply $(basename "$f") (sha256 $(sha256sum "$f" | cut -c1-16))"
      patch -d "$st" -p1 -F0 --no-backup-if-mismatch < "$f"
    done
  fi
  step "pico-copro p$p: make libpicocopro.a libpicocopro.so (dynamic) and copro-cli test_host (static)"
  make -C "$st" CC=gcc libpicocopro.a libpicocopro.so 2>&1 | tee "$st/make.log"
  make -C "$st" CC=gcc LDLIBS=-static copro-cli test_host 2>&1 | tee -a "$st/make.log"
  w=$(grep -c 'warning:' "$st/make.log" || true)
  [ "$w" = 0 ] && ok "p$p: 0 compiler warnings" || fail "p$p: $w compiler warnings"
  for b in copro-cli test_host; do
    if file "$st/$b" | grep -q 'statically linked'; then ok "p$p: $b is static"; else fail "p$p: $b is not static: $(file "$st/$b")"; fi
  done
  step "pico-copro p$p: test_host (static, aarch64 native)"
  set +e
  (cd "$st" && ./test_host) > "$st/test_host.out" 2>&1
  rc=$?
  set -e
  cat "$st/test_host.out"
  if [ "$rc" = 0 ] && grep -q ' 0 failures' "$st/test_host.out"; then ok "p$p: test_host passed"; else fail "p$p: test_host rc=$rc"; fi
done

SEL=$OUT/build/pico-copro-p$PATCHES
step "install pico-copro p$PATCHES"
install -m 0755 "$SEL/copro-cli" "$SEL/test_host" "$OUT/bin/"
install -m 0755 "$SEL/libpicocopro.so" "$OUT/lib/"

# ---------------------------------------------------------------------------------------
# difftest drivers, ABI tests, strace, glibc runtime
# ---------------------------------------------------------------------------------------
step "driver-native (static + dl) and the bionic syntax check"
make -C "$N" OUT="$OUT/bin" PICO="$SEL" static dl 2>&1 | tee "$OUT/build/driver-native.log"
make -C "$N" bionic-syntax 2>&1 | tee -a "$OUT/build/driver-native.log"
w=$(grep -c 'warning:' "$OUT/build/driver-native.log" || true)
[ "$w" = 0 ] && ok "driver-native: 0 warnings (glibc static, glibc dl, bionic syntax)" || fail "driver-native: $w warnings"

step "copro-driver: unchanged pico-copro/difftest/driver.c, glibc + -ldl (flags of difftest/run.sh)"
clang-19 -DTARGET_GLIBC -O2 -nostdinc -ffreestanding -fno-stack-protector -fPIC \
  -o "$OUT/bin/copro-driver" "$U/pico-copro/difftest/driver.c" -ldl

step "abi-tests (static, -Werror)"
gcc -static -O2 -g -std=gnu11 -Wall -Wextra -Werror -o "$OUT/bin/abi-tests" "$U/abi-tests/abi-tests.c"

# --- B8 sensor path (docs/b8-userspace.md): begin ---
step "B8: sensor tests (static, -Werror) and copro-cli-b8 (pico-copro with every patch)"
for t in sensor-abi sensor-smoke; do
  if [ ! -f "$U/sensor-tests/$t.c" ]; then echo "skip $t: no userspace/sensor-tests/$t.c"; continue; fi
  if gcc -static -O2 -g -std=gnu11 -Wall -Wextra -Werror -o "$OUT/bin/$t" "$U/sensor-tests/$t.c" &&
     file "$OUT/bin/$t" | grep -q 'statically linked'; then ok "$t built, static"
  elif [ "$t" = sensor-smoke ]; then   # separately authored, may still be in progress: not fatal here
    rm -f "$OUT/bin/$t"; echo "NOTE: sensor-smoke does not build (see the compiler output above); left out of bin/ and payload/b8"
  else fail "$t build"; fi
done
# bin/copro-cli stays the selected (default: baseline) build of the frozen P3 payload; the B8
# payloads need the patched command line (imu / sensor / timesync options), installed separately
install -m 0755 "$OUT/build/pico-copro-p1/copro-cli" "$OUT/bin/copro-cli-b8"
# --- B8 sensor path: end ---

step "strace + glibc runtime (/payload/lib)"
cp -L /usr/bin/strace "$OUT/bin/strace"
for l in /lib/ld-linux-aarch64.so.1 /lib/aarch64-linux-gnu/libc.so.6 /lib/aarch64-linux-gnu/libdl.so.2 \
         /lib/aarch64-linux-gnu/libpthread.so.0; do
  cp -L "$l" "$OUT/lib/"
done
for e in "$OUT/bin/strace" "$OUT/bin/driver-native-dl" "$OUT/bin/copro-driver" "$OUT/lib/libpicocopro.so"; do
  missing=$(ldd "$e" | awk '/=>/ { print $3 } /^\t\// { print $1 }' | while read -r l; do
              [ -f "$OUT/lib/$(basename "$l")" ] || echo "$(basename "$l")"; done)
  [ -z "$missing" ] && ok "$(basename "$e"): library closure in lib/ ($(ldd "$e" | grep -c '=>') libs)" ||
    fail "$(basename "$e"): missing in lib/: $missing"
done
for b in copro-cli test_host driver-native-static abi-tests; do
  file "$OUT/bin/$b" | grep -q 'statically linked' && ok "$b is static" || fail "$b is not static"
done

# ---------------------------------------------------------------------------------------
# self-test without devices: wait/timeout and error paths
# ---------------------------------------------------------------------------------------
if [ "$SELFTEST" = 1 ]; then
  T=$OUT/selftest
  L=$OUT/lib
  run() { # name expected_rc cmd...
    local name=$1 want=$2 rc; shift 2
    set +e
    (cd /tmp && "$@") > "$T/$name.out" 2> "$T/$name.err"
    rc=$?
    set -e
    echo "--- $name: rc=$rc (expected $want): $*"
    sed -n '1,12s/^/  out| /p' "$T/$name.out"
    sed -n '1,12s/^/  err| /p' "$T/$name.err"
    [ "$rc" = "$want" ] && ok "$name rc=$rc" || fail "$name rc=$rc, expected $want"
  }
  step "self-test: binaries without any device (expected failures)"
  run dn-static 4 env PSL_DN_WAIT_S=1 "$OUT/bin/driver-native-static"
  grep -qx 'step1 connect brpc_tracking_svr: NULL' "$T/dn-static.out" && ok "dn-static: step1 NULL" || fail "dn-static stdout"
  grep -q 'wait /dev/literpc_ctrl0 present: TIMEOUT after 1000 ms' "$T/dn-static.err" && ok "dn-static: wait timeout reported" || fail "dn-static stderr"
  run dn-dl 4 env PSL_DN_WAIT_S=1 "$L/ld-linux-aarch64.so.1" --library-path "$L" "$OUT/bin/driver-native-dl" "$L/libpicocopro.so" "$L/libpicocopro.so"
  grep -qx 'step1 connect brpc_tracking_svr: NULL' "$T/dn-dl.out" && ok "dn-dl: step1 NULL" || fail "dn-dl stdout"
  run dn-dl-usage 2 "$L/ld-linux-aarch64.so.1" --library-path "$L" "$OUT/bin/driver-native-dl"
  run dn-dl-badlib 3 "$L/ld-linux-aarch64.so.1" --library-path "$L" "$OUT/bin/driver-native-dl" /nonexistent.so /nonexistent.so
  run copro-driver 4 "$L/ld-linux-aarch64.so.1" --library-path "$L" "$OUT/bin/copro-driver" "$L/libpicocopro.so" "$L/libpicocopro.so"
  run abi-list 0 "$OUT/bin/abi-tests" --list
  run abi-nodev 1 "$OUT/bin/abi-tests" --wait 1
  echo "  abi-nodev: $(grep -c '^ok ' "$T/abi-nodev.out") ok / $(grep -c '^not ok ' "$T/abi-nodev.out") not ok / $(grep -c '# SKIP' "$T/abi-nodev.out") skip"
  [ "$(grep -c '^not ok ' "$T/abi-nodev.out")" = 2 ] && ok "abi-nodev: exactly lr01 and lq01 fail, the rest skip" || fail "abi-nodev counts"
  run abi-usage 2 "$OUT/bin/abi-tests" --bogus
  run cli-domains 0 "$OUT/bin/copro-cli" domains
  run cli-lookup 1 "$OUT/bin/copro-cli" lookup brpc_tracking_svr
  run cli-lq 1 "$OUT/bin/copro-cli" lq-info TestQueue
  # --- B8 sensor path: begin ---
  step "self-test: B8 binaries without any device (expected failures)"
  run sensor-abi-list 0 "$OUT/bin/sensor-abi" --list
  run sensor-abi-nodev 1 "$OUT/bin/sensor-abi" --wait 1
  [ "$(grep -c '^not ok ' "$T/sensor-abi-nodev.out")" = 2 ] && [ "$(grep -c '# SKIP' "$T/sensor-abi-nodev.out")" = "$(($("$OUT/bin/sensor-abi" --list | wc -l) - 2))" ] &&
    ok "sensor-abi-nodev: exactly n01 and n02 fail, the rest skip" || fail "sensor-abi-nodev counts"
  run sensor-abi-usage 2 "$OUT/bin/sensor-abi" --bogus
  run sensor-abi-simctl 1 "$OUT/bin/sensor-abi" --wait 1 --simctl "echo x"
  run cli-b8-imu 1 "$OUT/bin/copro-cli-b8" imu 1 --timeout-ms 100
  run cli-b8-imu-usage 2 "$OUT/bin/copro-cli-b8" imu --bogus
  run cli-b8-timesync 1 "$OUT/bin/copro-cli-b8" timesync --count 1
  # --- B8 sensor path: end ---
  step "self-test: strace recorder + normaliser (ptrace inside docker)"
  set +e
  (cd /tmp && PSL_DN_WAIT_S=1 "$L/ld-linux-aarch64.so.1" --library-path "$L" "$OUT/bin/strace" -f -q -X raw -s 1100 -xx \
     -o "$T/strace.raw" -e trace=openat,ioctl,mmap,munmap,read,write,close,getdents64,ppoll \
     -- "$OUT/bin/driver-native-static") > "$T/strace-run.out" 2> "$T/strace-run.err"
  rc=$?
  set -e
  echo "strace run rc=$rc ($(wc -l < "$T/strace.raw" 2>/dev/null || echo 0) raw lines)"
  if [ -s "$T/strace.raw" ]; then
    sed -n '1,20s/^/  raw| /p' "$T/strace.raw"
    python3 -I "$N/strace-norm.py" "$T/strace.raw" > "$T/strace.norm" && ok "strace-norm on a real trace" || fail "strace-norm"
    sed -n '1,30s/^/  norm| /p' "$T/strace.norm"
  else
    echo "  (no trace: ptrace not permitted in this container?)"; cat "$T/strace-run.err"
  fi
  python3 -I "$N/strace-norm.py" --self-test && ok "strace-norm self-test" || fail "strace-norm self-test"
fi

# ---------------------------------------------------------------------------------------
# payload directories
# ---------------------------------------------------------------------------------------
step "payloads"
mk_payload() { # name bins...
  local name=$1 d=$OUT/payload/$1; shift
  mkdir -p "$d/bin"
  install -m 0755 "$N/payloads/$name/run.sh" "$d/run.sh"
  install -m 0644 "$N/payloads/common.sh" "$d/common.sh"
  for b in "$@"; do install -m 0755 "$OUT/bin/$b" "$d/bin/$b"; done
}
mk_payload abi abi-tests
mk_payload cli copro-cli test_host
mk_payload scenario driver-native-static driver-native-dl copro-driver strace
cp -a "$OUT/lib" "$OUT/payload/scenario/lib"
mkdir -p "$OUT/payload/scenario/ref"
cp "$U/pico-copro/difftest/out/vendor.out" "$U/pico-copro/difftest/out/mine.out" "$OUT/payload/scenario/ref/"
# --- B8 sensor path: begin --- (base payload "b8": run.sh = the sensor-abi definition; the other
# B8 run names are composed over it from drivers/test/p3/payloads/<name>/run.sh)
mkdir -p "$OUT/payload/b8/bin"
install -m 0755 "$S/drivers/test/p3/payloads/sensor-abi/run.sh" "$OUT/payload/b8/run.sh"
install -m 0644 "$N/payloads/common.sh" "$OUT/payload/b8/common.sh"
install -m 0755 "$OUT/bin/copro-cli-b8" "$OUT/payload/b8/bin/copro-cli-b8"
for b in sensor-abi sensor-smoke; do [ ! -f "$OUT/bin/$b" ] || install -m 0755 "$OUT/bin/$b" "$OUT/payload/b8/bin/$b"; done
for n in sensor-abi cli-imu cli-timesync; do sh -n "$S/drivers/test/p3/payloads/$n/run.sh" && ok "payload definition $n: sh -n" || fail "payload definition $n"; done
# --- B8 sensor path: end ---
for d in "$OUT"/payload/*; do echo "$(basename "$d"): $(find "$d" -type f | wc -l) files, $(du -sh "$d" | cut -f1)"; done

step "BUILDINFO"
{
  echo "# out/userspace/BUILDINFO.txt - userspace/build.sh"
  echo "built_in=psl-stageb-base:1 $(uname -m)"
  echo "gcc=$(gcc --version | sed -n 1p)"
  echo "clang=$(clang-19 --version | sed -n 1p)"
  echo "glibc=$(ldd --version | sed -n 1p)"
  echo "strace=$(strace -V | sed -n 1p)"
  echo "PICO_PATCHES=$PATCHES"
  for f in "$U"/pico-copro-patches/*.patch; do echo "patch=$(basename "$f") $(sha256sum "$f" | cut -d' ' -f1)"; done
  echo "pico_copro_source=$(sha256sum "$U/pico-copro/SOURCE.txt" | cut -d' ' -f1) (SOURCE.txt)"
  (cd "$OUT" && find bin lib payload -type f | sort | while read -r f; do echo "$(sha256sum "$f" | cut -d' ' -f1)  $(stat -c %s "$f")  $f"; done)
} > "$OUT/BUILDINFO.txt"
grep -E '^(PICO|patch|gcc|clang|glibc|strace)' "$OUT/BUILDINFO.txt"
du -sh "$OUT"

step "result"
if [ "$FAILS" = 0 ]; then echo "BUILD OK (0 failures)"; else echo "BUILD FAILED ($FAILS failures)"; exit 1; fi
