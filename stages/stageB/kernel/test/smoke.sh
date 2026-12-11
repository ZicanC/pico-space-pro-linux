#!/usr/bin/env bash
# Smoke test of the stage B test kernel(s) in QEMU (Debian qemu-system-aarch64 of the
# psl-stageb-base image, TCG).
#
#   kernel/test/smoke.sh [base|debug|all]                main smoke boot per variant
#   kernel/test/smoke.sh <variant> selftest <name>       one boot with a deliberate bug
#   kernel/test/smoke.sh <variant> scs                   main smoke on -cpu max,pauth=off
#
# Main smoke boot: build hello_stageb.ko against the variant with build-ext-module.sh (W=1 C=1,
# no warning allowed), build hello_test (static), pack a busybox initramfs with the stage B
# builder initramfs/build-initramfs.sh (no devtmpfs; it loads rpmsg_ns.ko + virtio_rpmsg_bus.ko
# of the variant), boot it, run kernel/test/smoke-payload.sh (load/exercise/unload hello_stageb
# twice, unload the rpmsg modules), power off via PSCI.
#
# Selftest boot: same image, kernel command line psl.selftest=<name>[,<name>...]; the expected
# checker message is defined in expect_selftest() below. Fatal checkers end in a panic, which
# with panic=-1 and -no-reboot terminates QEMU. Non-fatal ones (debug variant) can share one
# boot; put lockdep first: the first KASAN report taints the kernel (B) and that switches
# lockdep off ("Disabling lock debugging due to kernel taint"). Evidence runs:
#   smoke.sh base selftest <cfi|ubsan-bounds|list|fortify|stack>        (one boot each)
#   smoke.sh debug selftest lockdep,atomic-sleep,ubsan-bounds,kasan-oob,kasan-uaf,leak
#   smoke.sh debug selftest cfi
#
# Logs: logs/kernel-build-smoke-<variant>[-<tag>].log (header, extmod build, serial console,
# verdict). Environment: QEMU_TIMEOUT (seconds, default 900), SMOKE_LOG_PREFIX (default
# kernel-build-smoke).
source "$(dirname "$0")/../../env.sh"
K=$STAGEB_DIR/kernel
: "${QEMU_TIMEOUT:=900}"

QEMU_BASE=(qemu-system-aarch64 -M virt,gic-version=3 -smp 2 -m 2G -accel tcg,thread=multi
           -display none -serial stdio -monitor none -nic none -no-reboot)

sha() { shasum -a 256 "$1" | cut -c1-16; }

# expect_selftest <variant> <name>: "<fatal|nonfatal> <ERE>[&&<ERE>...]", every ERE must match the log
expect_selftest() {
  case "$1:$2" in
    *:cfi)              echo "fatal CFI failure at hello_selftest_cfi" ;;
    base:ubsan-bounds)  echo "fatal Internal error: UBSAN: array index out of bounds" ;;
    debug:ubsan-bounds) echo "nonfatal UBSAN: array-index-out-of-bounds in .*hello_stageb.c" ;;
    *:list)             echo "fatal list_add double add" ;;
    *:fortify)          echo "fatal memcpy: detected buffer overflow: 32 byte write of buffer size 16" ;;
    *:stack)            echo "fatal stack-protector: Kernel stack is corrupted in: hello_selftest_stack" ;;
    debug:kasan-oob)    echo "nonfatal BUG: KASAN: slab-out-of-bounds in hello_selftest_kasan_oob|BUG: KFENCE: out-of-bounds write in hello_selftest_kasan_oob" ;;
    debug:kasan-uaf)    echo "nonfatal BUG: KASAN: slab-use-after-free in hello_selftest_kasan_uaf|BUG: KFENCE: use-after-free read in hello_selftest_kasan_uaf" ;;
    debug:lockdep)      echo "nonfatal WARNING: possible circular locking dependency detected" ;;
    debug:atomic-sleep) echo "nonfatal BUG: sleeping function called from invalid context at .*hello_stageb.c" ;;
    debug:leak)         echo "nonfatal func:hello_selftest_leak has [0-9]+ allocated at module unload&&memory allocation\(s\) from the module still alive&&^smoke: +unreferenced object 0x[0-9a-f]+ \(size [0-9]+\)&&^smoke: +hello_selftest_leak\+0x[0-9a-f]+/0x[0-9a-f]+ \[hello_stageb\]" ;;
    *) return 1 ;;
  esac
}

prepare() {   # prepare <variant> <smoke-log>: hello module, hello_test, initramfs
  local v=$1 log=$2 o=$OUT_DIR/kernel/$1/smoke
  [ -f "$OUT_DIR/kernel/$v/Image" ] || die "kernel variant $v is not built (out/kernel/$v/Image)"
  rm -rf "$o"; mkdir -p "$o/payload"
  {
    echo "### extmod build: kernel/build-ext-module.sh kernel/test/hello out/kernel/$v/test/hello $v W=1 C=1"
    WERROR=1 bash "$K/build-ext-module.sh" "$K/test/hello" "$OUT_DIR/kernel/$v/test/hello" "$v" W=1 C=1
    echo "### kCFI/SCS evidence in hello_stageb.ko (llvm-readelf/llvm-objdump)"
    drun -- bash -c "set -e; ko=/stageb/out/kernel/$v/test/hello/hello_stageb.ko
      llvm-readelf-19 -S \$ko | grep -E '\.kcfi_traps|__patchable|\.init\.text ' | sed 's/^ *//' || true
      # arm64 kCFI: the caller loads the type hash stored in front of the target and traps with BRK #0x8xxx on mismatch
      echo \"kCFI check sites (brk #0x8xxx): \$(llvm-objdump-19 -d --no-show-raw-insn \$ko | grep -cE 'brk[[:space:]]+#0x8[0-9a-f]{3}\b' || true)\"
      echo \"PAC (paciasp) in .text: \$(llvm-objdump-19 -d --no-show-raw-insn \$ko | grep -c paciasp)\"
      echo \"x18 used as a general register: \$(llvm-objdump-19 -d --no-show-raw-insn \$ko | grep -cE '\\bx18\\b' || true)\""
    echo "### hello_test (static, gcc)"
    drun -- bash -c "set -e; mkdir -p /stageb/out/kernel/test
      gcc -static -O2 -Wall -Wextra -Werror -I/stageb/kernel/test -o /stageb/out/kernel/test/hello_test /stageb/kernel/test/hello_test.c
      strip /stageb/out/kernel/test/hello_test; ls -l /stageb/out/kernel/test/hello_test"
  } >> "$log" 2>&1 || { tail -n 30 "$log"; die "preparation failed, see $log"; }
  cp "$OUT_DIR/kernel/$v/test/hello/hello_stageb.ko" "$OUT_DIR/kernel/test/hello_test" "$o/payload/"
  install -m 0755 "$K/test/smoke-payload.sh" "$o/payload/run.sh"
  printf '%s\n' "# modules of the kernel under test, loaded by /init in this order" \
    "/stageb/out/kernel/$v/modules/rpmsg_ns.ko" "/stageb/out/kernel/$v/modules/virtio_rpmsg_bus.ko" > "$o/modules.list"
  {
    echo "### initramfs: initramfs/build-initramfs.sh (sha256 $(sha "$STAGEB_DIR/initramfs/build-initramfs.sh"), init $(sha "$STAGEB_DIR/initramfs/init"))"
    bash "$STAGEB_DIR/initramfs/build-initramfs.sh" -o "$o/initramfs.cpio.gz" -m "$o/modules.list" -p "$o/payload"
  } >> "$log" 2>&1 || { tail -n 20 "$log"; die "initramfs build failed, see $log"; }
}

# boot <variant> <tag> <log> <cpu> <extra cmdline>: run QEMU once, serial console appended to log
boot() {
  local v=$1 tag=$2 log=$3 cpu=$4 extra=$5 name=psl-stageb-smoke-$1-$2
  local append="console=ttyAMA0 panic=-1 psl.payload_timeout=600 $extra"
  docker rm -f "$name" >/dev/null 2>&1 || true
  {
    echo "### qemu: $(drun -- qemu-system-aarch64 --version 2>/dev/null | sed -n 1p)"
    echo "### command: ${QEMU_BASE[*]} -cpu $cpu -kernel /stageb/out/kernel/$v/Image -initrd /stageb/out/kernel/$v/smoke/initramfs.cpio.gz -append \"$append\""
    echo "### Image sha256 $(sha "$OUT_DIR/kernel/$v/Image"), initramfs sha256 $(sha "$OUT_DIR/kernel/$v/smoke/initramfs.cpio.gz"), hard timeout ${QEMU_TIMEOUT}s"
    echo "### ----- serial console -----"
  } >> "$log"
  set +e
  drun --name "$name" -- bash -c '
      t0=$(date +%s.%N)
      timeout -k 10 "$0" "$@" < /dev/null | tr -d "\r"; rc=${PIPESTATUS[0]}
      t1=$(date +%s.%N)
      echo "### QEMU-EXIT rc=$rc wall_s=$(awk -v a="$t0" -v b="$t1" "BEGIN { printf \"%.1f\", b - a }")"' \
    "$QEMU_TIMEOUT" "${QEMU_BASE[@]}" -cpu "$cpu" \
    -kernel "/stageb/out/kernel/$v/Image" -initrd "/stageb/out/kernel/$v/smoke/initramfs.cpio.gz" \
    -append "$append" >> "$log" 2>&1
  set -e
  echo "### ----- end of serial console -----" >> "$log"
}

# timing <log>: boot-time facts from the console log
timing() {
  local log=$1 init_ts off_ts wall
  init_ts=$(grep -m1 'Run /init as init process' "$log" | sed -E 's/^\[ *([0-9.]+)\].*/\1/')
  off_ts=$(grep -m1 'reboot: Power down' "$log" | sed -E 's/^\[ *([0-9.]+)\].*/\1/')
  wall=$(sed -n 's/^### QEMU-EXIT rc=[0-9]* wall_s=//p' "$log")
  echo "kernel_to_init_s=${init_ts:-?} kernel_to_poweroff_s=${off_ts:-?} qemu_wall_s=${wall:-?}"
}

verdict() {   # verdict <log> <ok 0|1> <reasons...>
  local log=$1 okv=$2; shift 2
  {
    echo "### ----- verdict -----"
    printf '### check: %s\n' "$@"
    echo "### timing: $(timing "$log")"
    if [ "$okv" = 1 ]; then echo "### SMOKE-RESULT PASS"; else echo "### SMOKE-RESULT FAIL"; fi
  } >> "$log"
  tail -n $(( $# + 3 )) "$log" >&2
}

main_smoke() {   # main_smoke <variant> <tag> <cpu>
  local v=$1 tag=$2 cpu=$3 log okv=1 checks=() rc taint
  log=$LOG_DIR/${SMOKE_LOG_PREFIX:-kernel-build-smoke}-$v${tag:+-$tag}.log
  { echo "### stage B kernel smoke test: variant=$v tag=${tag:-main} $(date -u +%FT%TZ)"
    echo "### kernel: $(cat "$OUT_DIR/kernel/$v/kernelrelease"), $(grep -E '^build_seconds=' "$OUT_DIR/kernel/$v/build-info.txt")"
    echo "### scripts: smoke.sh $(sha "$0"), smoke-payload.sh $(sha "$K/test/smoke-payload.sh"), hello_stageb.c $(sha "$K/test/hello/hello_stageb.c"), hello_test.c $(sha "$K/test/hello_test.c")"
  } > "$log"
  log "smoke $v${tag:+ ($tag)}: preparing (log $log)"
  prepare "$v" "$log"
  log "smoke $v${tag:+ ($tag)}: booting (cpu $cpu)"
  boot "$v" "${tag:-main}" "$log" "$cpu" ""
  chk() { if eval "$2"; then checks+=("OK   $1"); else checks+=("FAIL $1"); okv=0; fi; }
  rc=$(sed -n 's/^### QEMU-EXIT rc=\([0-9]*\).*/\1/p' "$log")
  chk "QEMU exited with status 0 (rc=${rc:-?})" '[ "${rc:-1}" = 0 ]'
  chk "kernel reached /init" 'grep -q "Run /init as init process" "$log"'
  chk "/init loaded rpmsg_ns.ko (rc=0)" 'grep -q "^psl-init: insmod 1 rpmsg_ns.ko rc=0 OK" "$log"'
  chk "/init loaded virtio_rpmsg_bus.ko (rc=0)" 'grep -q "^psl-init: insmod 2 virtio_rpmsg_bus.ko rc=0 OK" "$log"'
  chk "payload: smoke: RESULT PASS" 'grep -q "^smoke: RESULT PASS" "$log"'
  chk "no failed payload check" '! grep -q "^smoke: FAIL" "$log"'
  chk "both hello rounds ran hello_test with PASS" '[ "$(grep -c "^hello_test: PASS" "$log")" -ge 2 ]'
  chk "clean power-off (reboot: Power down)" 'grep -q "reboot: Power down" "$log"'
  chk "no oops/panic/BUG/WARNING/KASAN/UBSAN/lockdep report" \
      '! grep -qE "Internal error:|Kernel panic|BUG:|WARNING:|Call trace:|UBSAN:|KASAN:|KFENCE:|possible circular locking|INFO: task .* blocked" "$log"'
  taint=$(sed -n 's/^smoke: tainted=//p' "$log")
  chk "taint after the run is only O=4096 (out-of-tree module), got ${taint:-?}" '[ "${taint:-x}" = 4096 ]'
  verdict "$log" "$okv" "${checks[@]}"
  [ "$okv" = 1 ]
}

selftest_boot() {   # selftest_boot <variant> <name[,name...]>
  local v=$1 names=$2 log okv=1 checks=() n kind pat rc
  log=$LOG_DIR/${SMOKE_LOG_PREFIX:-kernel-build-smoke}-$v-selftest-$(echo "$names" | tr ',' '+').log
  { echo "### stage B kernel checker test: variant=$v selftest=$names $(date -u +%FT%TZ)"
    echo "### kernel: $(cat "$OUT_DIR/kernel/$v/kernelrelease")"
  } > "$log"
  for n in ${names//,/ }; do expect_selftest "$v" "$n" >/dev/null || die "no expectation for selftest '$n' on $v"; done
  log "selftest $v $names: preparing (log $log)"
  prepare "$v" "$log"
  local extra="psl.selftest=$names psl.rounds=1"
  [ "$v" = debug ] && extra+=" kasan_multi_shot"
  log "selftest $v $names: booting"
  boot "$v" "selftest" "$log" max "$extra"
  rc=$(sed -n 's/^### QEMU-EXIT rc=\([0-9]*\).*/\1/p' "$log")
  chk() { if eval "$2"; then checks+=("OK   $1"); else checks+=("FAIL $1"); okv=0; fi; }
  chk "QEMU did not hit the hard timeout (rc=${rc:-?})" '[ -n "$rc" ] && [ "$rc" != 124 ] && [ "$rc" != 137 ]'
  for n in ${names//,/ }; do
    read -r kind pat < <(expect_selftest "$v" "$n")
    local p
    while [ -n "$pat" ]; do
      p=${pat%%&&*}
      chk "selftest $n: log matches /$p/" 'grep -qE "$p" "$log"'
      [ "$p" = "$pat" ] && pat="" || pat=${pat#*&&}
    done
    if [ "$kind" = fatal ]; then
      chk "selftest $n: fatal -> Kernel panic" 'grep -q "Kernel panic - not syncing" "$log"'
      chk "selftest $n: the module did not return from the bug" '! grep -q "selftest $n: returned (not fatal)" "$log"'
    else
      chk "selftest $n: non-fatal -> module init returned" 'grep -q "hello_stageb: selftest $n: returned (not fatal)" "$log"'
    fi
  done
  if [ "$kind" = nonfatal ]; then
    chk "non-fatal run ends with a clean power-off" 'grep -q "reboot: Power down" "$log" && [ "$rc" = 0 ]'
  fi
  verdict "$log" "$okv" "${checks[@]}"
  [ "$okv" = 1 ]
}

VARIANT=${1:-all}
case "$VARIANT" in all) variants=(base debug) ;; base|debug) variants=("$VARIANT") ;; *) die "usage: $0 [base|debug|all] [selftest <name>|scs]" ;; esac
case "${2:-}" in
  "") rc=0; for v in "${variants[@]}"; do main_smoke "$v" "" max || rc=1; done; exit $rc ;;
  scs) for v in "${variants[@]}"; do main_smoke "$v" scs max,pauth=off; done ;;
  selftest) [ -n "${3:-}" ] || die "selftest needs a name"; for v in "${variants[@]}"; do selftest_boot "$v" "$3"; done ;;
  *) die "unknown mode '$2'" ;;
esac
