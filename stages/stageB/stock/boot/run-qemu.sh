#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# run-qemu.sh - boot a kernel + initramfs in QEMU "virt" (TCG) and keep the serial log.
#
#   run-qemu.sh -i INITRD -l LOG [-k KERNEL] [-a "extra cmdline"] [-t SECONDS]
#               [-M MACHINE] [-c CPU] [-m MEM] [-s SMP] [-- extra qemu args ...]
#
#   -k KERNEL   arm64 Image.  Default: the stock GKI Image (/fw/boot/boot/kernel in
#               the container, referenced by path, never copied).
#   -i INITRD   initramfs made by ../../initramfs/build-initramfs.sh
#   -a APPEND   added to the default command line (see CMDLINE below)
#   -l LOG      serial log (CR removed).  A trailer line
#               "[run-qemu] exit=<qemu status> wall=<s>s" is appended.
#   -t SECONDS  hard timeout, default 300 (exit status 124 = timed out)
#   -M/-c/-m/-s machine, cpu, memory, cpus; defaults below
#   extra args  appended to the QEMU command line (devices, drives ...)
#
# Environment: QEMU_BIN (default qemu-system-aarch64 of the base image; set it to
# a pinned build later), NO_DEFAULT_CMDLINE=1 to pass only -a.
#
# Works from the macOS host (re-executes itself in the psl-stageb-base container;
# host paths must be below stageb-qemu, except -k which may be anywhere) or inside
# the container.
#
# Why each default option is there (measured, see docs/p0-stock-boot.md):
#   -M virt,gic-version=3   GICv3 + ITS (its=on is the default): PCI MSI/MSI-X need it.
#                           The TCG default would be GICv2 (+v2m).
#   -cpu max                ARMv8/9 feature superset incl. PAC/BTI, like the real SoC;
#                           QEMU 10 uses the fast impdef PAC algorithm.
#   -smp 2 -m 2G            project limits; the stock kernel needs far less.
#   -nodefaults             no default NIC: the Debian package has no efi-virtio.rom
#                           and QEMU would refuse to start; also no stray devices.
#   -display none -serial stdio   PL011 (ttyAMA0) on stdout.
#   -no-reboot              a guest reset ends QEMU: the stock kernel reboots on
#                           panic (CONFIG_PANIC_TIMEOUT=-1), so a panic terminates the run.
#   console=ttyAMA0         comes after the built-in console=ttynull, hence becomes
#                           /dev/console.  earlycon shows messages before the PL011
#                           driver probes.  loglevel=8 puts KERN_DEBUG lines on
#                           the console too.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

KERNEL="" INITRD="" APPEND="" LOG="" TIMEOUT=300
MACHINE="virt,gic-version=3" CPU=max MEM=2G SMP=2
CMDLINE="console=ttyAMA0 earlycon loglevel=8"
while getopts "k:i:a:l:t:M:c:m:s:h" opt; do
  case "$opt" in
    k) KERNEL=$OPTARG ;;
    i) INITRD=$OPTARG ;;
    a) APPEND=$OPTARG ;;
    l) LOG=$OPTARG ;;
    t) TIMEOUT=$OPTARG ;;
    M) MACHINE=$OPTARG ;;
    c) CPU=$OPTARG ;;
    m) MEM=$OPTARG ;;
    s) SMP=$OPTARG ;;
    h) sed -n '3,22p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) exit 2 ;;
  esac
done
shift $((OPTIND - 1))
[ -n "$INITRD" ] && [ -n "$LOG" ] || { echo "run-qemu.sh: -i and -l are required" >&2; exit 2; }

# ---------------------------------------------------------------- host side
if [ ! -e /.dockerenv ]; then
  # shellcheck source=../../env.sh
  source "$HERE/../../env.sh"
  abspath() { local p; case "$1" in /*) p=$1 ;; *) p=$PWD/$1 ;; esac; echo "$(cd "$(dirname "$p")" && pwd)/$(basename "$p")"; }
  to_container() {
    local p; p=$(abspath "$1")
    case "$p" in
      "$STAGEB_DIR"/*) echo "/stageb/${p#"$STAGEB_DIR"/}" ;;
      *) die "路径必须在 $STAGEB_DIR 之下: $1" ;;
    esac
  }
  mounts=()
  kopt=()
  if [ -n "$KERNEL" ]; then
    k=$(abspath "$KERNEL")
    case "$k" in
      "$STAGEB_DIR"/*) kopt=(-k "/stageb/${k#"$STAGEB_DIR"/}") ;;
      "$PSL_WORK/$PSL_FW_VERSION"/*) kopt=(-k "/fw/${k#"$PSL_WORK/$PSL_FW_VERSION"/}") ;;
      *) mounts+=(-v "$(dirname "$k"):/kernel-in:ro"); kopt=(-k "/kernel-in/$(basename "$k")") ;;
    esac
  fi
  mkdir -p "$(dirname "$LOG")"
  # extra qemu args: translate host paths that appear as file=<path> / path=<path>
  extra=()
  for a in "$@"; do
    case "$a" in
      *"$STAGEB_DIR"/*) a=${a//"$STAGEB_DIR"//stageb} ;;
    esac
    extra+=("$a")
  done
  drun --name "psl-stageb-stockboot-$$" -e QEMU_BIN -e NO_DEFAULT_CMDLINE ${mounts[@]+"${mounts[@]}"} -- \
    /stageb/stock/boot/run-qemu.sh ${kopt[@]+"${kopt[@]}"} -i "$(to_container "$INITRD")" -l "$(to_container "$LOG")" \
    -a "$APPEND" -t "$TIMEOUT" -M "$MACHINE" -c "$CPU" -m "$MEM" -s "$SMP" -- ${extra[@]+"${extra[@]}"}
  exit $?
fi

# ----------------------------------------------------------- container side
: "${KERNEL:=/fw/boot/boot/kernel}"
: "${QEMU_BIN:=qemu-system-aarch64}"
[ -f "$KERNEL" ] || { echo "run-qemu.sh: kernel not found: $KERNEL" >&2; exit 2; }
[ -f "$INITRD" ] || { echo "run-qemu.sh: initrd not found: $INITRD" >&2; exit 2; }
[ "${NO_DEFAULT_CMDLINE:-0}" = 1 ] && CMDLINE=""
CMDLINE="${CMDLINE:+$CMDLINE }$APPEND"

cmd=("$QEMU_BIN" -M "$MACHINE" -cpu "$CPU" -smp "$SMP" -m "$MEM"
     -nodefaults -display none -serial stdio -no-reboot
     -kernel "$KERNEL" -initrd "$INITRD" -append "$CMDLINE" "$@")

mkdir -p "$(dirname "$LOG")"
{
  echo "[run-qemu] $("$QEMU_BIN" --version | head -1)"
  echo "[run-qemu] kernel=$KERNEL sha256=$(sha256sum "$KERNEL" | cut -c1-16) initrd=$INITRD ($(stat -c %s "$INITRD") bytes)"
  printf '[run-qemu] cmd:'; printf ' %q' "${cmd[@]}"; echo
} > "$LOG"

start=$(date +%s.%N)
set +e
# tr: the guest tty turns \n into \r\n; NULs would make the log "binary".  sed: the id of the kernel's built-in
# module signing certificate is not needed in the evidence logs, and no e-mail address (some kernel banners
# carry one) is kept either.
timeout -k 5 "$TIMEOUT" "${cmd[@]}" < /dev/null 2>&1 \
  | tr -d '\r\000' \
  | sed -u -E -e 's/(X\.509 cert .*: )[0-9a-f]{40}/\1<key-id>/' -e 's/<[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+>/<email>/g' >> "$LOG"
rc=${PIPESTATUS[0]}
set -e
end=$(date +%s.%N)
wall=$(awk -v a="$start" -v b="$end" 'BEGIN { printf "%.1f", b - a }')
echo "[run-qemu] exit=$rc wall=${wall}s" >> "$LOG"
echo "[run-qemu] exit=$rc wall=${wall}s log=$LOG" >&2
exit "$rc"
