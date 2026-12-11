#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# build-in-container.sh - container part of userspace/bionic/build-root.sh (psl-stageb-base:1).
# Mounts expected: /stageb = stageb-qemu (rw), /fwfs = extracted stock partitions (ro),
# /apex = extracted runtime APEX directory (ro, contains com.android.runtime/).
# Environment: BIONIC_SELFTEST=1|0, SOURCE_DATE_EPOCH.
#
# Steps: 1 build the bionic programs + psl-logd into out/bionic/build/; 2 assemble the root
# (linker64, DT_NEEDED closure of every ELF, scripts, linker config) into out/bionic/root/;
# 3 static checks (closure complete, every undefined dynamic symbol defined by the closure);
# 4 MANIFEST.txt, root.cpio (entries payload/bionic/...), sizes; 5 payload directories;
# 6 optional self-test: run the root with chroot in this container (Docker VM kernel).
# Every vendor file stays below /stageb/out (never distributed).
set -euo pipefail
export LC_ALL=C
: "${SOURCE_DATE_EPOCH:=1700000000}"
: "${BIONIC_SELFTEST:=1}"

SRC=/stageb/userspace/bionic
OUT=/stageb/out/bionic
B=$OUT/build
APEX=/apex/com.android.runtime
RT=$APEX/lib64/bionic
VENDOR=/fwfs/vendor/lib64
SYSTEM=/fwfs/system/system/lib64
MINI=/stageb/userspace/pico-copro/difftest
NATIVE=/stageb/difftest/native
PREFIX=payload/bionic
FAIL=0

step() { printf '\n== %s\n' "$*"; }
ok() { printf 'OK   %s\n' "$*"; }
fail() { printf 'FAIL %s\n' "$*"; FAIL=1; }
die() { printf 'FAIL %s\n' "$*"; exit 1; }

step "inputs"
for f in "$APEX/bin/linker64" "$RT/libc.so" "$RT/libdl.so" "$VENDOR/literpc.so" "$VENDOR/lite_queue.so" \
         "$MINI/driver.c" "$MINI/crt_bionic.c" "$MINI/mini.h"; do
  [ -f "$f" ] || die "missing input $f"
  printf '%-48s %8s  %s\n' "$f" "$(stat -L -c %s "$f")" "$(sha256sum "$f" | cut -c1-16)"
done
echo "toolchain: $(clang-19 --version | head -n1); $(gcc --version | head -n1)"

# ------------------------------------------------------------------ 1. programs
step "1 build"
rm -rf "$B"
mkdir -p "$B"
CL=(clang-19 --target=aarch64-linux-android30 -DTARGET_BIONIC -O2 -nostdinc -ffreestanding
    -fno-stack-protector -fPIC -fuse-ld=lld-19 -nostdlib)
EXE=(-pie -fPIE -Wl,--dynamic-linker=/system/bin/linker64 -Wl,-z,now)
W=(-Wall -Wextra -Werror)
build() { echo "+ $*"; "$@" 2>&1; }

# crt (difftest/crt_bionic.c, unchanged) as an object, shared by our programs
build "${CL[@]}" -c -o "$B/crt_bionic.o" "$MINI/crt_bionic.c" || fail "crt_bionic.o"
build "${CL[@]}" "${W[@]}" -I"$SRC/src" "${EXE[@]}" -o "$B/bionic-smoke" \
  "$SRC/src/bionic-smoke.c" "$B/crt_bionic.o" "$RT/libc.so" "$RT/libdl.so" || fail "bionic-smoke"
build "${CL[@]}" "${W[@]}" -I"$SRC/src" -shared -Wl,-soname,libpslprops.so -Wl,-z,now \
  -o "$B/libpslprops.so" "$SRC/src/pslprops.c" "$RT/libc.so" || fail "libpslprops.so"
# unchanged pico-copro/difftest/driver.c, flags of pico-copro/difftest/run.sh
build "${CL[@]}" "${EXE[@]}" -o "$B/copro-driver-bionic" "$MINI/driver.c" "$MINI/crt_bionic.c" \
  "$RT/libc.so" "$RT/libdl.so" || fail "copro-driver-bionic"
# difftest/native/driver-native.c through its own Makefile (target bionic, output below out/)
if [ -f "$NATIVE/driver-native.c" ] && [ -f "$NATIVE/Makefile" ]; then
  build make -s -C "$NATIVE" OUT="$B" BIONIC_RT="$RT" bionic || fail "driver-native-bionic"
else
  fail "difftest/native/driver-native.c missing: no driver-native-bionic"
fi
# psl-logd: static glibc
build gcc -static -O2 "${W[@]}" -o "$B/psl-logd" "$SRC/src/psl-logd.c" && strip "$B/psl-logd" || fail "psl-logd"
for p in bionic-smoke libpslprops.so copro-driver-bionic driver-native-bionic psl-logd; do
  [ -f "$B/$p" ] && echo "$p: $(file -b "$B/$p" | cut -d, -f1-6)"
done
[ "$FAIL" = 0 ] && ok "programs built (our sources with -Wall -Wextra -Werror)" || die "build failed"

# ------------------------------------------------------------------ 2. root
step "2 root"
ST=$(mktemp -d /tmp/bionic-root.XXXXXX)
trap 'rm -rf "$ST"' EXIT
R=$ST/root
mkdir -p "$R"/{system/bin,system/lib64,vendor/lib64,linkerconfig,payload/bin,psl/bin,dev,proc,sys,tmp,data}
install -m 0755 "$APEX/bin/linker64" "$R/system/bin/linker64"
install -m 0644 "$VENDOR/literpc.so" "$R/vendor/lib64/literpc.so"
install -m 0644 "$VENDOR/lite_queue.so" "$R/vendor/lib64/lite_queue.so"
for p in bionic-smoke copro-driver-bionic driver-native-bionic; do install -m 0755 "$B/$p" "$R/system/bin/$p"; done
install -m 0644 "$B/libpslprops.so" "$R/system/lib64/libpslprops.so"
install -m 0755 "$B/psl-logd" "$R/psl/bin/psl-logd"
install -m 0644 "$SRC/guest/ld.config.txt" "$R/linkerconfig/ld.config.txt"
install -m 0644 "$SRC/guest/props.txt" "$R/psl/props.txt"
install -m 0644 "$SRC/guest/bionic-lib.sh" "$R/bionic-lib.sh"
install -m 0755 "$SRC/guest/run-in-root.sh" "$R/run-in-root.sh"
install -m 0755 "$SRC/guest/run-vendor-driver.sh" "$R/run-vendor-driver.sh"
declare -A ORIGIN=(
  [system/bin/linker64]="apex:bin/linker64" [vendor/lib64/literpc.so]="vendor:lib64/literpc.so"
  [vendor/lib64/lite_queue.so]="vendor:lib64/lite_queue.so"
)

needed() { llvm-readelf-19 -d "$1" 2>/dev/null | sed -n 's/.*(NEEDED).*\[\(.*\)\]/\1/p'; }

# resolve NAME: vendor first, then system (symlinks into the runtime APEX followed), then the
# runtime APEX itself; prints "<root dir> <source file> <origin label>"
resolve() {
  local n=$1 d f
  for d in "$VENDOR" "$SYSTEM" "$RT" "$APEX/lib64"; do
    [ -e "$d/$n" ] || continue
    f=$(readlink -f "$d/$n")
    [ -f "$f" ] || continue
    case "$d" in
      "$VENDOR") echo "vendor/lib64 $f vendor:lib64/$n" ;;
      "$SYSTEM") echo "system/lib64 $f system:lib64/$n$([ "$f" != "$d/$n" ] && echo " -> ${f#/apex/}")" ;;
      *) echo "system/lib64 $f apex:${f#"$APEX"/}" ;;
    esac
    return 0
  done
  return 1
}

declare -A HAVE=()
for f in "$R"/vendor/lib64/* "$R"/system/lib64/*; do HAVE[$(basename "$f")]=1; done
queue=("$R/vendor/lib64/literpc.so" "$R/vendor/lib64/lite_queue.so" "$R/system/bin/bionic-smoke"
       "$R/system/bin/copro-driver-bionic" "$R/system/bin/driver-native-bionic" "$R/system/lib64/libpslprops.so")
printf '%-24s %-26s %s\n' "library" "needed by" "source"
while [ ${#queue[@]} -gt 0 ]; do
  elf=${queue[0]}; queue=("${queue[@]:1}")
  for n in $(needed "$elf"); do
    [ -n "${HAVE[$n]:-}" ] && continue
    if ! r=$(resolve "$n"); then fail "cannot resolve $n (needed by ${elf#"$R"/})"; continue; fi
    read -r dir srcf label <<< "$r"
    install -m 0644 "$srcf" "$R/$dir/$n"
    HAVE[$n]=1
    ORIGIN[$dir/$n]=${r#* * }
    printf '%-24s %-26s %s\n' "$n" "$(basename "$elf")" "${r#* * }"
    queue+=("$R/$dir/$n")
  done
done
[ "$FAIL" = 0 ] || die "closure incomplete"
# vendor vs system copies of the same library (only one can be loaded in the single namespace)
for f in "$R"/vendor/lib64/*; do
  n=$(basename "$f")
  [ -e "$SYSTEM/$n" ] || continue
  if cmp -s "$f" "$(readlink -f "$SYSTEM/$n")"; then echo "note: vendor and system $n are identical"
  else echo "note: vendor $n differs from system $n (vendor copy used, as in the device's vendor namespace)"; fi
done
ok "root assembled: $(find "$R" -type f | wc -l) files"

# ------------------------------------------------------------------ 3. static checks
step "3 static checks"
# a) every DT_NEEDED of every ELF resolves inside the root; executables use /system/bin/linker64
while IFS= read -r -d '' f; do
  file -b "$f" | grep -q '^ELF' || continue
  rel=${f#"$R"/}
  for n in $(needed "$f"); do
    [ -f "$R/vendor/lib64/$n" ] || [ -f "$R/system/lib64/$n" ] || fail "$rel: NEEDED $n not in the root"
  done
  interp=$(llvm-readelf-19 -l "$f" 2>/dev/null | sed -n 's/.*\[Requesting program interpreter: \(.*\)\]/\1/p')
  [ -z "$interp" ] || [ -f "$R$interp" ] || fail "$rel: interpreter $interp not in the root"
done < <(find "$R" -type f -print0 | sort -z)
[ "$FAIL" = 0 ] && ok "every DT_NEEDED and PT_INTERP resolves inside the root"
# b) every non-weak undefined dynamic symbol of the vendor libraries and our programs is
#    defined by some library of the root (names compared without version)
defs=$(mktemp)
for f in "$R"/vendor/lib64/*.so "$R"/system/lib64/*.so; do
  llvm-nm-19 -D --defined-only "$f" 2>/dev/null | awk '{print $NF}' | sed 's/@.*//'
done | sort -u > "$defs"
for f in "$R"/vendor/lib64/*.so "$R"/system/lib64/*.so "$R"/system/bin/bionic-smoke \
         "$R"/system/bin/copro-driver-bionic "$R"/system/bin/driver-native-bionic; do
  miss=$(llvm-nm-19 -D --undefined-only "$f" 2>/dev/null | awk '$1 == "U" {print $2}' | sed 's/@.*//' | sort -u |
         comm -23 - "$defs" | tr '\n' ' ')
  if [ -n "$miss" ]; then fail "${f#"$R"/}: undefined symbols not defined in the root: $miss"
  else echo "symbols ok: ${f#"$R"/} ($(llvm-nm-19 -D --undefined-only "$f" | grep -c ' U '))"; fi
done
rm -f "$defs"
[ "$FAIL" = 0 ] && ok "all strong undefined dynamic symbols are defined inside the root" || die "static checks failed"

# ------------------------------------------------------------------ 4. manifest, cpio, sizes
step "4 manifest, root.cpio, sizes"
{
  echo "# bionic root (userspace/bionic/build-root.sh): path size sha256[0:16] origin"
  echo "# origin: vendor:/system:/apex: = stock firmware file (never distribute), build: = our build, guest: = our script"
  while IFS= read -r -d '' f; do
    rel=${f#"$R"/}
    case "$rel" in
      system/bin/linker64|vendor/*|system/lib64/*) o=${ORIGIN[$rel]:-} ;;
      *) o="" ;;
    esac
    [ "$rel" = system/lib64/libpslprops.so ] && o=build:src/pslprops.c
    case "$rel" in
      system/bin/bionic-smoke) o=build:src/bionic-smoke.c ;;
      system/bin/copro-driver-bionic) o=build:pico-copro/difftest/driver.c ;;
      system/bin/driver-native-bionic) o=build:difftest/native/driver-native.c ;;
      psl/bin/psl-logd) o=build:src/psl-logd.c ;;
      *.sh|*.txt) [ -z "$o" ] && o=guest:$(basename "$rel") ;;
    esac
    printf '%s %s %s %s\n' "/$rel" "$(stat -c %s "$f")" "$(sha256sum "$f" | cut -c1-16)" "${o:-?}"
  done < <(find "$R" -type f -print0 | sort -z)
} > "$ST/MANIFEST.txt"
install -m 0644 "$ST/MANIFEST.txt" "$R/MANIFEST.txt"
cat "$R/MANIFEST.txt"

rm -rf "$OUT/root" "$OUT/root.cpio"
mkdir -p "$OUT"
cp -a "$R" "$OUT/root"
# archive with the entries payload/bionic/...: append to an initramfs (the kernel unpacks
# concatenated archives) or unpack at / of a payload tree
mkdir -p "$ST/arc/$PREFIX"
cp -a "$R/." "$ST/arc/$PREFIX/"
find "$ST/arc" -exec touch -h -d "@$SOURCE_DATE_EPOCH" {} +
(cd "$ST/arc" && find . -mindepth 1 -print0 | sort -z | cpio --null -o -H newc --owner 0:0 --reproducible --quiet) > "$OUT/root.cpio"
gz=$(gzip -n -6 -c "$OUT/root.cpio" | wc -c)
vendor_bytes=$(awk '$4 ~ /^(vendor|system|apex):/ {s += $2} END {print s}' "$R/MANIFEST.txt")
own_bytes=$(awk '$4 !~ /^(vendor|system|apex):/ && $1 !~ /^#/ {s += $2} END {print s}' "$R/MANIFEST.txt")
echo "root: $(du -sk "$R" | cut -f1) KiB on disk, $(find "$R" -type f | wc -l) files, $(awk '$1 !~ /^#/ {s += $2} END {print s}' "$R/MANIFEST.txt") bytes of file data (stock files $vendor_bytes, ours $own_bytes)"
echo "root.cpio: $(stat -c %s "$OUT/root.cpio") bytes, gzip -6 $gz bytes, sha256 $(sha256sum "$OUT/root.cpio" | cut -c1-16)"
ok "out/bionic/root and out/bionic/root.cpio written"

# ------------------------------------------------------------------ 5. payloads
step "5 payloads"
rm -rf "$OUT/payload" "$OUT/payload-scenario"
mkdir -p "$OUT/payload"
install -m 0755 "$SRC/guest/payload-run.sh" "$OUT/payload/run.sh"
cp -a "$R" "$OUT/payload/bionic"
ok "out/bionic/payload (run.sh + bionic/): standalone test payload"
US=/stageb/out/userspace/payload/scenario
if [ -f "$US/run.sh" ]; then
  mkdir -p "$OUT/payload-scenario"
  cp -a "$US/." "$OUT/payload-scenario/"
  rm -rf "$OUT/payload-scenario/bionic"
  cp -a "$R" "$OUT/payload-scenario/bionic"
  ok "out/bionic/payload-scenario = out/userspace/payload/scenario + bionic/ (psl.ut.variant=vendor)"
else
  echo "note: $US missing (userspace/build.sh not run): no payload-scenario"
fi

# ------------------------------------------------------------------ 6. self-test
if [ "$BIONIC_SELFTEST" = 1 ]; then
  step "6 self-test in this container (chroot, Docker VM kernel $(uname -r))"
  T=$ST/selftest
  mkdir -p "$T/bb"
  cp -a "$R" "$T/root"
  busybox --install -s "$T/bb"
  # busybox applets first, like the initramfs; no /proc/cmdline knobs -> defaults
  # st NAME [VAR=VALUE...] SCRIPT ARGS...: one run of a guest script, root $T/root (or BIONIC_ROOT=)
  st() { local n=$1; shift
         env -i PATH="$T/bb" BIONIC_ROOT="$T/root" BIONIC_TMP="$T/tmp-$n" PSL_DN_WAIT_S=1 PSL_DN_EVENT_WAIT_S=1 \
           "$T/bb/env" "$@"; }
  set +e
  st smoke "$T/bb/sh" "$T/root/run-in-root.sh" /system/bin/bionic-smoke > "$T/smoke.out" 2> "$T/smoke.err"; rc=$?
  set -e
  sed 's/^/smoke.out | /' "$T/smoke.out"; sed 's/^/smoke.err | /' "$T/smoke.err"
  [ "$rc" = 0 ] && ok "self-test smoke rc=0" || fail "self-test smoke rc=$rc"
  grep -q '^smoke: dlopen /vendor/lib64/literpc.so ok' "$T/smoke.out" && grep -q '^smoke: done' "$T/smoke.out" ||
    fail "self-test smoke output incomplete"
  grep -q 'linker' "$T/smoke.err" && fail "linker diagnostics on stderr (see smoke.err)" || ok "no linker warnings"
  set +e
  st native "$T/bb/sh" "$T/root/run-vendor-driver.sh" > "$T/native.out" 2> "$T/native.err"; rc=$?
  set -e
  sed 's/^/native.out | /' "$T/native.out"; sed 's/^/native.err | /' "$T/native.err"
  if [ "$rc" = 4 ] && grep -q '^step1 connect brpc_tracking_svr: NULL$' "$T/native.out"; then
    ok "self-test driver-native (vendor libraries): step1 NULL, exit 4 (no LiteRPC devices, expected)"
  else
    fail "self-test driver-native rc=$rc"
  fi
  [ -z "$(grep -v '^step1 connect brpc_tracking_svr: NULL$' "$T/native.out")" ] && ok "driver stdout = only driver lines" ||
    fail "unexpected lines in the driver stdout"
  set +e
  st orig "$T/bb/sh" "$T/root/run-vendor-driver.sh" /system/bin/copro-driver-bionic /vendor/lib64/literpc.so /vendor/lib64/lite_queue.so \
    > "$T/orig.out" 2> "$T/orig.err"; rc=$?
  set -e
  sed 's/^/orig.out | /' "$T/orig.out"; sed 's/^/orig.err | /' "$T/orig.err"
  [ "$rc" = 4 ] && ok "self-test copro-driver (driver.c, vendor libraries): exit 4" || fail "self-test copro-driver rc=$rc"
  grep -q 'logcat: .*failed to connect server for ep: brpc_tracking_svr\.$' "$T/native.err" &&
    ! grep -q 'logcat: events' "$T/native.err" && ok "liblog messages complete (no drop record)" ||
    fail "liblog messages missing or dropped"
  grep -q "prop: get ro.arch -> 0 ''" "$T/smoke.err" && ok "property queries logged by libpslprops.so" ||
    fail "no property log"
  # controls: values from a props file; bionic's own __system_property_get; no linker config
  printf 'ro.build.version.sdk=36\n' > "$T/root/psl/test-props.txt"
  set +e
  st pfile BIONIC_PROPS=/psl/test-props.txt PSL_SMOKE_LQ=0 "$T/bb/sh" "$T/root/run-in-root.sh" /system/bin/bionic-smoke \
    > "$T/pfile.out" 2> "$T/pfile.err"
  st poff BIONIC_PROPS=off PSL_SMOKE_LQ=0 "$T/bb/sh" "$T/root/run-in-root.sh" /system/bin/bionic-smoke \
    > "$T/poff.out" 2> "$T/poff.err"
  set -e
  grep -q "^smoke: property ro.build.version.sdk -> 2 '36'$" "$T/pfile.out" && ok "props file: value delivered" ||
    fail "props file: $(grep property "$T/pfile.out")"
  grep -q "^smoke: property ro.build.version.sdk -> 0 ''$" "$T/poff.out" && ! grep -q 'prop: get' "$T/poff.err" &&
    grep -q '^smoke: done' "$T/poff.out" && ok "props off: bionic's own function, empty value, smoke passes" ||
    fail "props off: $(grep property "$T/poff.out")"
  cp -a "$T/root" "$T/root-nocfg"
  rm "$T/root-nocfg/linkerconfig/ld.config.txt"
  set +e
  st nocfg BIONIC_ROOT="$T/root-nocfg" PSL_SMOKE_LQ=0 PSL_SMOKE_CONNECT=0 "$T/bb/sh" "$T/root-nocfg/run-in-root.sh" \
    /system/bin/bionic-smoke > "$T/nocfg.out" 2> "$T/nocfg.err"
  set -e
  sed 's/^/nocfg.err | /' "$T/nocfg.err" | grep -i linker || true
  grep -qi 'linker' "$T/nocfg.err" && ok "control: without ld.config.txt the linker warns (so the config is in use)" ||
    echo "note: no linker warning without ld.config.txt"
  grep -q " $T/root" /proc/mounts && fail "mounts left: $(grep -c " $T/root" /proc/mounts)" || ok "mounts undone"
fi

step "result"
[ "$FAIL" = 0 ] && echo "bionic root build: PASS" || { echo "bionic root build: FAIL"; exit 1; }
