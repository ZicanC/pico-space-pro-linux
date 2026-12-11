#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# run-load-test.sh - boot the UNMODIFIED stock GKI Image in QEMU (virt, TCG) with a tiny busybox
# initramfs and run a module load scenario.
#
#   run-load-test.sh <scenario> [timeout-seconds]
#
#   test/scenarios/<scenario>.sh     guest part, sourced by test/initramfs/init (helpers: load,
#                                    unload, mkdevnode)
#   test/scenarios/<scenario>.files  "<container path> <guest path>" per line (paths in the
#                                    container: /stageb = stageb-qemu, /fwfs = stock fs images)
#
# The initramfs goes to out/modbuild/initramfs/<scenario>.cpio.gz (it may contain stock
# modules: out/ only, never distributed).  Log: logs/p0-modbuild-load-<scenario>.log unless
# LOG=<path below stageb-qemu> is set.  CPU=<qemu cpu model> overrides -cpu max (e.g. cortex-a53:
# no PAC, so the kernel's dynamic shadow call stack patches PAC instructions into SCS pushes,
# module code included).  MACHINE=<-M value> overrides virt,gic-version=3 (e.g. add ,mte=on to
# activate the stock kernel's KASAN_HW_TAGS).  Exit status: 0 if the guest reached "PSL-INIT: end".
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[ $# -ge 1 ] || { sed -n '4,21p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 2; }
SCEN=$1 TMO=${2:-300}

# ---------------------------------------------------------------- host side
if [ ! -e /.dockerenv ]; then
  # shellcheck source=../../../env.sh
  source "$HERE/../../../env.sh"
  : "${LOG:=$LOG_DIR/p0-modbuild-load-$SCEN.log}"
  case "$LOG" in "$STAGEB_DIR"/*) ;; *) die "LOG must be below $STAGEB_DIR" ;; esac
  drun --name "psl-stageb-modload-$$" -e LOG="/stageb/${LOG#"$STAGEB_DIR"/}" -e CPU="${CPU:-max}" \
    -e MACHINE="${MACHINE:-virt,gic-version=3}" -- \
    /stageb/stock/modbuild/test/run-load-test.sh "$SCEN" "$TMO"
  exit $?
fi

# ----------------------------------------------------------- container side
T=/stageb/stock/modbuild/test
S=$T/scenarios
[ -f "$S/$SCEN.sh" ] && [ -f "$S/$SCEN.files" ] || { echo "unknown scenario $SCEN" >&2; exit 2; }
O=/stageb/out/modbuild/initramfs
mkdir -p "$O" "$(dirname "$LOG")"
spec=$O/$SCEN.spec
{
  for d in /bin /dev /proc /sys /tmp /lib /lib/modules /etc; do echo "dir $d 755"; done
  echo "nod /dev/console 600 c 5 1"
  echo "nod /dev/null 666 c 1 3"
  echo "file /bin/busybox /bin/busybox 755"
  for a in $(/bin/busybox --list); do [ "$a" = busybox ] || echo "slink /bin/$a busybox 777"; done
  echo "file /init $T/initramfs/init 755"
  echo "file /scenario.sh $S/$SCEN.sh 644"
  while read -r src dst; do
    case "$src" in ''|'#'*) continue ;; esac
    [ -f "$src" ] || { echo "missing input: $src" >&2; exit 1; }
    echo "file $dst $src 755"
  done < "$S/$SCEN.files"
} > "$spec"
python3 -I /stageb/stock/modbuild/tools/mkcpio.py "$O/$SCEN.cpio.gz" "$spec"

KERNEL=/fw/boot/boot/kernel
cmd=(qemu-system-aarch64 -M "${MACHINE:-virt,gic-version=3}" -cpu "${CPU:-max}" -smp 2 -m 2G -accel tcg,thread=multi
     -display none -serial stdio -monitor none -nic none -no-reboot
     -kernel "$KERNEL" -initrd "$O/$SCEN.cpio.gz"
     -append "console=ttyAMA0 earlycon loglevel=8 rdinit=/init")
{
  echo "[load-test] scenario=$SCEN $(date -u +%FT%TZ)"
  echo "[load-test] $(qemu-system-aarch64 --version | head -1)"
  echo "[load-test] kernel=$KERNEL sha256=$(sha256sum "$KERNEL" | cut -c1-16)... (stock Image, unmodified)"
  printf '[load-test] cmd:'; printf ' %q' "${cmd[@]}"; echo
  echo "[load-test] files in the initramfs:"
  while read -r src dst; do
    case "$src" in ''|'#'*) continue ;; esac
    echo "[load-test]   $dst <- $src sha256=$(sha256sum "$src" | cut -c1-16)"
  done < "$S/$SCEN.files"
} > "$LOG"
start=$(date +%s)
set +e
timeout -k 5 "$TMO" "${cmd[@]}" < /dev/null 2>&1 | tr -d '\r\000' \
  | sed -u -E 's/(X\.509 cert .*: )[0-9a-f]{40}/\1<key-id>/' >> "$LOG"
rc=${PIPESTATUS[0]}
set -e
echo "[load-test] qemu exit=$rc wall=$(( $(date +%s) - start ))s" >> "$LOG"
if grep -q '^PSL-INIT: end' "$LOG"; then
  echo "[load-test] guest reached the end of the scenario" >> "$LOG"
  echo "run-load-test.sh: $SCEN done (qemu rc=$rc), log $LOG" >&2
  exit 0
fi
echo "[load-test] guest did NOT reach the end of the scenario" >> "$LOG"
echo "run-load-test.sh: $SCEN did not finish (qemu rc=$rc), log $LOG" >&2
exit 1
