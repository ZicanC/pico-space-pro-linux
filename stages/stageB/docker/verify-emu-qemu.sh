#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# verify-emu-qemu.sh - prove, by running it, that the devtools image psl-emu-vivian-qemu:1
# has everything `psl emu` needs (stage B10, docs/b10-devtools-qemu.md):
#   user-mode networking (-netdev user + hostfwd), 9p (-fsdev local + virtio-9p-pci),
#   virtio-gpu-pci, a VNC/display backend, HMP screendump, and -M virt + vivian-ep actually
#   starting (optionally booting a kernel).
#
#   docker/verify-emu-qemu.sh [--kernel IMAGE [--initrd FILE] [--dtb FILE] [--append CMDLINE]]
#                             [--out DIR] [--wait SECONDS]
#
# Without --kernel the machine starts without a guest (enough for every feature check except
# "a guest lights the console"). With --kernel the files are mounted read-only into the
# container and the guest runs for --wait seconds before the screendump.
# Artefacts (serial log, screendump PPM, HMP output, QEMU stderr) land in --out
# (default logs/b10-devq-verify/).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Docker-backend script: its subject is the psl-emu-vivian-qemu Docker image (psl emu --runner docker, CI),
# so running it is the explicit Docker opt-in that stages/stageB/env.sh asks for (M5.8).
export PSL_STAGEB_RUNNER=docker
# shellcheck source=../env.sh
source "$HERE/../env.sh"

IMAGE=${EMU_QEMU_IMAGE:-psl-emu-vivian-qemu:1}
OUTDIR=$LOG_DIR/b10-devq-verify
KERNEL='' INITRD='' DTB='' APPEND="console=ttyAMA0 earlycon" WAIT=12
MACHINE=virt MEM=1024 SMP=2 VADDR=
while [ $# -gt 0 ]; do
  case "$1" in
    --kernel) KERNEL=$2; shift 2 ;;
    --initrd) INITRD=$2; shift 2 ;;
    --dtb)    DTB=$2; shift 2 ;;
    --append) APPEND=$2; shift 2 ;;
    --out)    OUTDIR=$2; shift 2 ;;
    --wait)   WAIT=$2; shift 2 ;;
    --machine) MACHINE=$2; shift 2 ;;     # must match the DTB when --dtb is used
    --mem)    MEM=$2; shift 2 ;;
    --smp)    SMP=$2; shift 2 ;;
    --vivian-addr) VADDR=$2; shift 2 ;;   # e.g. 0x2 when the guest expects a fixed BDF (vivian-ep is created first, so the slot is free)
    *) die "unknown argument: $1" ;;
  esac
done
rm -rf "$OUTDIR"; mkdir -p "$OUTDIR"
OUTDIR="$(cd "$OUTDIR" && pwd -P)"      # docker -v needs an absolute path

mounts=()
kargs=""
if [ -n "$KERNEL" ]; then
  [ -f "$KERNEL" ] || die "no such kernel: $KERNEL"
  mounts+=(-v "$(cd "$(dirname "$KERNEL")" && pwd)/$(basename "$KERNEL"):/in/kernel:ro")
  kargs="-kernel /in/kernel -append '$APPEND'"
  if [ -n "$INITRD" ]; then
    [ -f "$INITRD" ] || die "no such initrd: $INITRD"
    mounts+=(-v "$(cd "$(dirname "$INITRD")" && pwd)/$(basename "$INITRD"):/in/initrd:ro")
    kargs="$kargs -initrd /in/initrd"
  fi
  if [ -n "$DTB" ]; then
    [ -f "$DTB" ] || die "no such dtb: $DTB"
    mounts+=(-v "$(cd "$(dirname "$DTB")" && pwd)/$(basename "$DTB"):/in/dtb:ro")
    kargs="$kargs -dtb /in/dtb"
  fi
fi

read -r -d '' SCRIPT <<'EOS' || true
set -uo pipefail
Q=/opt/vivian-qemu/bin/qemu-system-aarch64
cd /out
fail=0
say() { printf '%s\n' "$*"; }
ck() { if [ "$1" = 0 ]; then say "VERIFY PASS  $2"; else say "VERIFY FAIL  $2"; fail=1; fi; }

say "== image identity"
cat /opt/vivian-qemu/MODEL_BUILD
"$Q" --version | head -n1
say "sha256 $(sha256sum $Q | cut -c1-64)"

say "== feature lists"
"$Q" -M virt -netdev help > netdev-help.txt 2>&1
grep -qw user netdev-help.txt; ck $? "-netdev help lists 'user' (slirp)"
"$Q" -M virt -device help > device-help.txt 2>&1
grep -q '"virtio-9p-pci"' device-help.txt; ck $? "-device help has virtio-9p-pci (virtfs/9p)"
grep -q '"virtio-gpu-pci"' device-help.txt; ck $? "-device help has virtio-gpu-pci"
grep -q '"vivian-ep"' device-help.txt; ck $? "-device help has vivian-ep"
# VNC is not a -display backend (it is configured with -vnc), so the proof that it is
# compiled in is the machine below accepting -vnc and HMP 'info vnc' answering.
"$Q" -M virt -display help > display-help.txt 2>&1
say "-display backends: $(sed -n '2,$p' display-help.txt | tr '\n' ' ' | cut -c1-80)"
if grep -qwE 'gtk|sdl' display-help.txt; then ck 1 "gtk/sdl stay disabled"; else ck 0 "gtk/sdl stay disabled"; fi

say "== machine: -M MACHINE_PLACEHOLDER + vivian-ep + user netdev + 9p + virtio-gpu + vnc"
mkdir -p /out/share && echo hello > /out/share/marker
set -x
"$Q" -M MACHINE_PLACEHOLDER -cpu max -smp SMP_PLACEHOLDER -m MEM_PLACEHOLDER -accel tcg,thread=multi \
  -display none -vnc :9 -no-reboot \
  -device vivian-epVADDR_PLACEHOLDER,pose-producer=on,sensor-run=timer,pose-basis=app,pose-confidence=1,transcript=/out/vivian.transcript \
  -netdev user,id=net0,hostfwd=tcp::12222-:22 -device virtio-net-pci,netdev=net0,romfile= \
  -fsdev local,id=share,path=/out/share,security_model=none \
  -device virtio-9p-pci,fsdev=share,mount_tag=pslshare \
  -device virtio-gpu-pci \
  -serial file:/out/serial.log \
  -monitor unix:/out/mon.sock,server=on,wait=off \
  KARGS_PLACEHOLDER > /out/qemu.stderr 2>&1 &
qpid=$!
set +x
for i in $(seq 1 60); do [ -S /out/mon.sock ] && break; sleep 0.5; done
ck $([ -S /out/mon.sock ] && echo 0 || echo 1) "QEMU started with all of the above (-vnc :9 accepted)"
sleep WAIT_PLACEHOLDER
printf 'info status\ninfo pci\ninfo qtree\ninfo network\ninfo vnc\nscreendump /out/screen.ppm\n' \
  | socat -T 25 - unix-connect:/out/mon.sock > /out/hmp.txt 2>&1
ck $(grep -qE 'status: (running|paused)' /out/hmp.txt && echo 0 || echo 1) "HMP over socat works (info status)"
ck $(grep -q '1e93:100b' /out/hmp.txt && echo 0 || echo 1) "info pci shows the vivian-ep endpoint 1e93:100b"
ck $(grep -q 'dev: virtio-gpu-pci' /out/hmp.txt && echo 0 || echo 1) "info qtree shows virtio-gpu-pci"
ck $(grep -q 'dev: virtio-9p-pci' /out/hmp.txt && echo 0 || echo 1) "info qtree shows virtio-9p-pci (9p share attached)"
ck $(grep -qE 'net0|user redir|VLAN|hub' /out/hmp.txt && echo 0 || echo 1) "info network shows the user netdev"
ck $(grep -qiE 'Server: .*:(5909|9)|auth: none' /out/hmp.txt && echo 0 || echo 1) "VNC is compiled in: -vnc :9 accepted and 'info vnc' answers"
ck $([ -s /out/screen.ppm ] && echo 0 || echo 1) "HMP screendump wrote a frame of the virtio-gpu output: $(head -c 15 /out/screen.ppm 2>/dev/null | tr -d '\000' | tr '\n' ' ')($(stat -c%s /out/screen.ppm 2>/dev/null || echo 0) bytes)"
printf 'quit\n' | socat -T 10 - unix-connect:/out/mon.sock >/dev/null 2>&1 || true
wait $qpid 2>/dev/null
if [ -s /out/serial.log ]; then
  say "== guest serial (last 15 lines)"; tail -n 15 /out/serial.log
  ck 0 "a guest wrote to the console ($(wc -l < /out/serial.log) lines)"
else
  say "NOTE no --kernel given (or the guest printed nothing): console output not verified here"
fi
if [ -s /out/vivian.transcript ]; then
  say "== device transcript (first 8 lines)"; head -n 8 /out/vivian.transcript
  ck 0 "vivian-ep wrote its transcript ($(wc -l < /out/vivian.transcript) lines)"
fi
rm -f /out/mon.sock
say "== verify overall: $([ $fail = 0 ] && echo PASS || echo FAIL)"
exit $fail
EOS
SCRIPT=${SCRIPT//KARGS_PLACEHOLDER/$kargs}
SCRIPT=${SCRIPT//WAIT_PLACEHOLDER/$WAIT}
SCRIPT=${SCRIPT//MACHINE_PLACEHOLDER/$MACHINE}
SCRIPT=${SCRIPT//MEM_PLACEHOLDER/$MEM}
SCRIPT=${SCRIPT//SMP_PLACEHOLDER/$SMP}
SCRIPT=${SCRIPT//VADDR_PLACEHOLDER/${VADDR:+,bus=pcie.0,addr=$VADDR}}

log "验证 $IMAGE -> $OUTDIR"
rc=0
docker run --rm --platform "$DOCKER_PLATFORM" --name "psl-stageb-devq-verify-$$" \
  -v "$OUTDIR:/out" ${mounts[@]+"${mounts[@]}"} "$IMAGE" \
  bash -c "$SCRIPT" 2>&1 | tee "$OUTDIR/verify.log" || rc=$?
exit $rc
