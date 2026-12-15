#!/usr/bin/env bash
# Smoke test of the pinned QEMU build and the vivian-ep skeleton device.
#
#   smoke-test.sh [case...]
#
#   qtest         no kernel: qtest-skel.py (transcript v2; replaces the retired qtest-smoke.py)
#   qtest-apis    no kernel: DMA, virtual-clock timer and MSI checked with QEMU's "edu" device
#   icount        mainline test kernel booted 3x with -icount, fixed seed and RTC, one vCPU:
#                 the transcripts including virtual timestamps must be bit-identical
#   test-flat     mainline test kernel (stageA), vivian-ep directly on pcie.0
#   test-switch   mainline test kernel, vivian-ep behind root port + switch (BDF 04:00.0,
#                 the place the stock device tree gives the endpoint)
#   stock-flat    stock GKI Image, vivian-ep on pcie.0
#   stock-switch  stock GKI Image, behind root port + switch
#
# Default: all cases. Evidence is written to logs/qemu-build-smoke-<case>.{serial,transcript}.log
# and the summary to logs/qemu-build-smoke-summary.log (a run with a case subset writes
# logs/qemu-build-smoke-summary-<cases>.log instead, so the full-run summary is kept; override
# with SMOKE_SUMMARY=path). Exit status 1 if any check fails.  SMOKE_TIMEOUT=seconds per boot
# (default 300).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../env.sh
source "$HERE/../../env.sh"
stageb_docker_gate   # QEMU 构建的冒烟（含原厂内核启动）在 Docker 卷和工具容器里；drun 有的在 $(...) 里：开头就拦

QEMU_DIR="$HERE/.."
ALL_CASES="qtest qtest-apis icount test-flat test-switch stock-flat stock-switch"
if [ $# -eq 0 ] || [ "$*" = "$ALL_CASES" ]; then
  set -- $ALL_CASES
  SUMMARY="${SMOKE_SUMMARY:-$LOG_DIR/qemu-build-smoke-summary.log}"
else
  SUMMARY="${SMOKE_SUMMARY:-$LOG_DIR/qemu-build-smoke-summary-$(IFS=-; echo "$*").log}"
fi
FAILED=0

note() { printf '%s\n' "$*" | tee -a "$SUMMARY"; }

# expect FILE REGEX DESCRIPTION
expect() {
  if grep -Eq -- "$2" "$1" 2>/dev/null; then
    note "  PASS  $3"
  else
    note "  FAIL  $3   (no match for /$2/ in $(basename "$1"))"
    FAILED=1
  fi
}

run_qtest() {
  # P3 (ref-a): the v1-era qtest-smoke.py was retired (it hard-coded transcript v1 and
  # transcript-config=on); this case now runs its v2 successor qtest-skel.py.
  local out="$LOG_DIR/qemu-build-smoke-qtest.log" rc=0
  note "== qtest (qtest-skel.py, transcript v2)"
  QEMU_VOLUME="${QEMU_VOLUME:-psl-stageb-qemu}" python3 "$HERE/qtest-skel.py" > "$out" 2>&1 || rc=$?
  expect "$out" '^QTEST-SKEL: PASS$' "qtest: IDs, capabilities, BARs, transcript v2, MSI rules, link, hooks, determinism (rc=$rc)"
}

run_qtest_apis() {
  local out="$LOG_DIR/qemu-build-smoke-qtest-apis.log" rc=0
  note "== qtest-apis"
  drun -v psl-stageb-qemu:/qemu-build:ro --name "psl-stageb-qemu-qtest-$$" -- \
    timeout -k 10 120 python3 /stageb/qemu/test/qtest-apis.py > "$out" 2>&1 || rc=$?
  expect "$out" '^QTEST-APIS: PASS$' "qtest-apis: pci_dma_read/write, QEMU_CLOCK_VIRTUAL timer, msi_notify (edu reference device, rc=$rc)"
}

# Reproducible mode: virtual time from the instruction counter, deterministic guest RNG
# seed and RTC, a single vCPU. Three boots must give the same transcript, timestamps included.
run_icount() {
  local i rc sums="" tr serial
  note "== icount (kernel /stagea/test-kernel/Image, -icount shift=0 -smp 1, 3 runs)"
  for i in 1 2 3; do
    tr="$LOG_DIR/qemu-build-smoke-icount-$i.transcript.log"
    serial="$LOG_DIR/qemu-build-smoke-icount-$i.serial.log"
    rc=0
    rm -f "$tr" "$serial"
    QEMU_TIMEOUT="${SMOKE_TIMEOUT:-300}" "$QEMU_DIR/run-qemu.sh" \
        -M virt,gic-version=3 -cpu max -smp 1 -m 2G \
        -display none -nodefaults -no-reboot -serial stdio \
        -icount shift=0,sleep=off -seed 42 -rtc base=2026-01-01T00:00:00,clock=vm \
        -kernel /stagea/test-kernel/Image -initrd /stageb/qemu/test/out/initramfs.cpio \
        -append "console=ttyAMA0 rdinit=/init panic=-1" \
        -device "vivian-ep,transcript-vtime=on,transcript=/stageb/logs/$(basename "$tr")" \
        < /dev/null > "$serial.raw" 2>&1 || rc=$?
    tr -d '\r' < "$serial.raw" > "$serial"; rm -f "$serial.raw"
    expect "$serial" 'SMOKE: done' "run $i: guest script ran to the end (qemu exit status $rc)"
    expect "$tr" '^[0-9]+ W bar4 0x07c00040 8 0x1122334455667788 @[0-9]+$' "run $i: transcript lines carry virtual time"
    sums="$sums $(drun -- sha256sum "/stageb/logs/$(basename "$tr")" | cut -c1-64)"
  done
  # shellcheck disable=SC2086
  set -- $sums
  note "  transcript sha256: $1 $2 $3"
  if [ "$1" = "$2" ] && [ "$2" = "$3" ]; then
    note "  PASS  three runs give bit-identical transcripts (timestamps included)"
  else
    note "  FAIL  transcripts differ between runs"; FAILED=1
  fi
}

# run_boot CASE KERNEL(container path) flat|switch
run_boot() {
  local name="$1" kernel="$2" topo="$3" rc=0 t0=$SECONDS bdf porttype
  local serial="$LOG_DIR/qemu-build-smoke-$name.serial.log"
  local tr="$LOG_DIR/qemu-build-smoke-$name.transcript.log"
  local tr_guest="/stageb/logs/qemu-build-smoke-$name.transcript.log"
  local -a dev

  if [ "$topo" = switch ]; then
    # root port -> switch upstream -> downstream ports at 02:01.0 and 02:02.0; the second one
    # leads to bus 4, i.e. the endpoint sits at 04:00.0 as in the stock device tree
    dev=(-device pcie-root-port,id=rp0,bus=pcie.0,chassis=1
         -device x3130-upstream,id=sw_up,bus=rp0
         -device xio3130-downstream,id=sw_dn1,bus=sw_up,chassis=2,addr=1
         -device xio3130-downstream,id=sw_dn2,bus=sw_up,chassis=3,addr=2
         -device "vivian-ep,bus=sw_dn2,transcript=$tr_guest")
    bdf=0000:04:00.0 porttype=0      # PCI Express Endpoint
  else
    dev=(-device "vivian-ep,transcript=$tr_guest")
    bdf=0000:00:01.0 porttype=9      # Root Complex Integrated Endpoint
  fi

  note "== $name (kernel $kernel, topology $topo)"
  rm -f "$serial" "$tr"
  QEMU_TIMEOUT="${SMOKE_TIMEOUT:-300}" "$QEMU_DIR/run-qemu.sh" \
      -M virt,gic-version=3 -cpu max -smp 2 -m 2G \
      -display none -nodefaults -no-reboot -serial stdio \
      -kernel "$kernel" -initrd /stageb/qemu/test/out/initramfs.cpio \
      -append "console=ttyAMA0 earlycon rdinit=/init panic=-1" \
      "${dev[@]}" < /dev/null > "$serial.raw" 2>&1 || rc=$?
  tr -d '\r' < "$serial.raw" > "$serial"; rm -f "$serial.raw"   # serial console emits CRLF
  note "  qemu exit status $rc after $((SECONDS - t0)) s (124 = timeout)"

  expect "$serial" "SMOKE: vivian-ep at $bdf" "guest sees 1e93:100b at $bdf"
  expect "$serial" 'SMOKE: bar0 .* size=65536$' "BAR0 assigned, 64 KiB"
  expect "$serial" 'SMOKE: bar2 .* size=16384$' "BAR2 assigned, 16 KiB"
  expect "$serial" 'SMOKE: bar4 .* size=134217728$' "BAR4 assigned, 128 MiB"
  expect "$serial" 'SMOKE: cap 0x40 id=0x01 PM' "PM capability at 0x40"
  expect "$serial" 'SMOKE: cap 0x50 id=0x05 MSI .* vectors=32 64bit=1 pvm=1' "MSI capability at 0x50: 32 vectors, 64-bit, per-vector masking"
  expect "$serial" "SMOKE: cap 0x70 id=0x10 PCIe .* porttype=$porttype\$" "PCI Express capability at 0x70, port type $porttype"
  expect "$serial" 'SMOKE: done' "guest script ran to the end"
  expect "$tr" '^[0-9]+ W cfg 0x00000010 4 0xffffffff$' "transcript: kernel BAR0 sizing write"
  expect "$tr" '^[0-9]+ W cfg 0x00000020 4 0xffffffff$' "transcript: kernel BAR4 sizing write"
  expect "$tr" '^[0-9]+ R bar0 0x00000700 2 0x0000$' "transcript: 16-bit read BAR0+0x700"
  expect "$tr" '^[0-9]+ W bar0 0x00008024 4 0x00000a55$' "transcript: 32-bit write BAR0+0x8024"
  expect "$tr" '^[0-9]+ W bar2 0x00001020 4 0x00000001$' "transcript: 32-bit write BAR2+0x1020"
  expect "$tr" '^[0-9]+ R bar2 0x00003fff 1 0x00$' "transcript: 8-bit read of the last byte of BAR2"
  expect "$tr" '^[0-9]+ W bar4 0x06500170 1 0x07$' "transcript: 8-bit write BAR4+0x6500170"
  expect "$tr" '^[0-9]+ W bar4 0x07c00040 8 0x1122334455667788$' "transcript: 64-bit write BAR4+0x7c00040"
  expect "$tr" '^[0-9]+ R bar4 0x07fffff8 8 0x0000000000000000$' "transcript: 64-bit read of the last qword of BAR4"
}

: > "$SUMMARY"
note "# smoke test $(date -u +%Y-%m-%dT%H:%M:%SZ), cases: $*"

"$HERE/build-initramfs.sh"

for c in "$@"; do
  case "$c" in
    qtest)        run_qtest ;;
    qtest-apis)   run_qtest_apis ;;
    icount)       run_icount ;;
    test-flat)    run_boot "$c" /stagea/test-kernel/Image flat ;;
    test-switch)  run_boot "$c" /stagea/test-kernel/Image switch ;;
    stock-flat)   run_boot "$c" /fw/boot/boot/kernel flat ;;
    stock-switch) run_boot "$c" /fw/boot/boot/kernel switch ;;
    *) die "未知用例: $c" ;;
  esac
done

if [ "$FAILED" = 0 ]; then note "SMOKE RESULT: PASS"; else note "SMOKE RESULT: FAIL"; fi
exit "$FAILED"
