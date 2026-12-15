#!/bin/bash
# make-virt-dtb.sh - build a device tree for QEMU's "virt" machine that carries the stock
# co-processor nodes.
#
#   1. let QEMU dump the machine-generated DTB for the given machine options
#   2. decompile it (dtc)
#   3. generate a prelude with labels/macros for the machine nodes (virt-prelude.py)
#   4. preprocess prelude + copro-nodes.dtsi (+ extra -i files) with cpp and append them
#   5. compile to out/dts/virt-copro.dtb and print what was added
#
# The DTB only fits a machine started with the same -machine/-cpu/-smp/-m and the same QEMU
# version: QEMU rewrites /memory, /psci and (with -append/-initrd) parts of /chosen in a user
# DTB, nothing else (docs/p0-dt.md).  The matching options are stored next to the DTB in
# <out>.args, the QEMU version in <out>.qemu.  -P dumps with the pinned QEMU build (docker
# volume psl-stageb-qemu, the one that has vivian-ep) instead of Debian's qemu-system-aarch64.
#
# Works on the macOS host (re-executes itself in the psl-stageb-base container) and inside
# the container.  Host paths given to -o/-i must be inside the stageb-qemu directory.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../env.sh"

usage() {
  cat <<EOF
usage: ${0##*/} [options] [-- extra qemu args for the dump]
  -M, --machine STR   machine and its options        (default: ${PSL_QEMU_MACHINE:-virt,gic-version=3})
  -c, --cpu STR       cpu model                      (default: ${PSL_QEMU_CPU:-max})
  -s, --smp N         number of cpus                 (default: ${PSL_QEMU_SMP:-2})
  -m, --mem SIZE      RAM size                       (default: ${PSL_QEMU_MEM:-2G})
  -o, --out FILE      output DTB                     (default: out/dts/virt-copro.dtb)
  -i, --dtsi FILE     additional .dtsi appended after copro-nodes.dtsi (repeatable)
  -n, --no-copro      do not append copro-nodes.dtsi (only prelude + -i files)
  -D NAME[=VALUE]     cpp define for the .dtsi files (repeatable), see copro-nodes.dtsi
  -P, --pinned-qemu   use the pinned QEMU build: $PINNED_BIN
                      from docker volume $PINNED_VOLUME (qemu/build-qemu.sh)
      --qemu BIN      qemu binary                    (default: ${PSL_QEMU_BIN:-qemu-system-aarch64})
  -h, --help
EOF
}

PINNED_VOLUME=psl-stageb-qemu
PINNED_BIN=/qemu-build/install/bin/qemu-system-aarch64
MACHINE=${PSL_QEMU_MACHINE:-virt,gic-version=3}
CPU=${PSL_QEMU_CPU:-max}
SMP=${PSL_QEMU_SMP:-2}
MEM=${PSL_QEMU_MEM:-2G}
QEMU_BIN=${PSL_QEMU_BIN:-qemu-system-aarch64}
OUT="$OUT_DIR/dts/virt-copro.dtb"
DTSI=()
DEFS=()
EXTRA=()
COPRO=1
PINNED=0
while [ $# -gt 0 ]; do
  case "$1" in
    -M|--machine) MACHINE=$2; shift 2;;
    -c|--cpu) CPU=$2; shift 2;;
    -s|--smp) SMP=$2; shift 2;;
    -m|--mem) MEM=$2; shift 2;;
    -o|--out) OUT=$2; shift 2;;
    -i|--dtsi) DTSI+=("$2"); shift 2;;
    -n|--no-copro) COPRO=0; shift;;
    -D) DEFS+=("-D$2"); shift 2;;
    -D*) DEFS+=("$1"); shift;;
    -P|--pinned-qemu) PINNED=1; QEMU_BIN=$PINNED_BIN; shift;;
    --qemu) QEMU_BIN=$2; shift 2;;
    -h|--help) usage; exit 0;;
    --) shift; EXTRA=("$@"); break;;
    *) usage >&2; die "unknown option: $1";;
  esac
done

# -P on the host (M5.8): the pinned QEMU (qemu/VERSION + vivian-ep) also exists as the native macOS build of
# qemu/build-qemu-macos.py; use it instead of the docker volume unless docker was asked for explicitly.
NATIVE_PINNED=$STAGEB_DIR/out/macos/qemu-system-aarch64
if [ "$PINNED" = 1 ] && [ -z "${PSL_IN_CONTAINER:-}" ] && ! stageb_docker_ok && [ -x "$NATIVE_PINNED" ]; then
  QEMU_BIN=$NATIVE_PINNED
fi

# Not inside the tool container: run there.  Paths below stageb-qemu are translated to /stageb.
if ! command -v "$QEMU_BIN" >/dev/null 2>&1 || ! command -v dtc >/dev/null 2>&1; then
  [ -z "${PSL_IN_CONTAINER:-}" ] || die "$QEMU_BIN or dtc missing inside the container (-P needs -v $PINNED_VOLUME:/qemu-build:ro)"
  stageb_docker_gate "make-virt-dtb.sh runs on the host when qemu-system-aarch64 (Homebrew; -P: the native build $NATIVE_PINNED from qemu/build-qemu-macos.py) and dtc (brew install dtc) are on PATH"
  to_container() {
    local p=$1
    case "$p" in /*) ;; *) p="$PWD/$p";; esac
    case "$p" in
      "$STAGEB_DIR"/*) printf '/stageb/%s' "${p#"$STAGEB_DIR"/}";;
      *) die "path outside $STAGEB_DIR is not visible in the container: $p";;
    esac
  }
  args=(-M "$MACHINE" -c "$CPU" -s "$SMP" -m "$MEM" --qemu "$QEMU_BIN" -o "$(to_container "$OUT")")
  [ "$COPRO" = 1 ] || args+=(-n)
  for f in ${DTSI[@]+"${DTSI[@]}"}; do args+=(-i "$(to_container "$f")"); done
  args+=(${DEFS[@]+"${DEFS[@]}"})
  [ ${#EXTRA[@]} -eq 0 ] || args+=(-- "${EXTRA[@]}")
  dargs=(-e PSL_IN_CONTAINER=1)
  if [ "$PINNED" = 1 ]; then
    docker volume inspect "$PINNED_VOLUME" >/dev/null 2>&1 || die "no docker volume $PINNED_VOLUME (qemu/build-qemu.sh)"
    dargs+=(-v "$PINNED_VOLUME:/qemu-build:ro")
  fi
  drun "${dargs[@]}" -- bash /stageb/stock/dts/make-virt-dtb.sh "${args[@]}"
  exit $?
fi

export PYTHONDONTWRITEBYTECODE=1
case "$OUT" in /*) ;; *) OUT="$PWD/$OUT";; esac
B="${OUT%.dtb}.build"          # intermediates, kept for inspection
rm -rf "$B"; mkdir -p "$B" "$(dirname "$OUT")"

QARGS=(-cpu "$CPU" -smp "$SMP" -m "$MEM" -display none -nic none ${EXTRA[@]+"${EXTRA[@]}"})
log "dump: $QEMU_BIN -machine $MACHINE -cpu $CPU -smp $SMP -m $MEM ${EXTRA[*]:-}"
"$QEMU_BIN" -machine "$MACHINE,dumpdtb=$B/virt-base.dtb" "${QARGS[@]}" >"$B/qemu-dump.log" 2>&1 || true
if [ ! -s "$B/virt-base.dtb" ]; then      # newer QEMU: -machine dumpdtb= was replaced by -dumpdtb
  "$QEMU_BIN" -machine "$MACHINE" -dumpdtb "$B/virt-base.dtb" "${QARGS[@]}" >>"$B/qemu-dump.log" 2>&1 || true
fi
[ -s "$B/virt-base.dtb" ] || { cat "$B/qemu-dump.log" >&2; die "QEMU did not dump a DTB"; }

dtc -q -I dtb -O dts -o "$B/virt-base.dts" "$B/virt-base.dtb"
# /chosen/{kaslr,rng}-seed are random per dump.  Zero them so that the same inputs give a
# byte-identical DTB.  QEMU refills rng-seed at every machine reset; kaslr-seed stays 0 and the
# kernel then takes its KASLR seed from RNDR (-cpu max) unless "nokaslr" is on the command line.
python3 - "$B/virt-base.dts" <<'PY'
import re, sys
p = sys.argv[1]
s = open(p).read()
s, n = re.subn(r"(\b(?:kaslr|rng)-seed = <)([^>]*)(>;)",
              lambda m: m.group(1) + " ".join("0x00" for _ in m.group(2).split()) + m.group(3), s)
open(p, "w").write(s)
PY
python3 "$HERE/virt-prelude.py" "$B/virt-base.dtb" > "$B/virt-prelude.dtsi"

SRCS=("$B/virt-prelude.dtsi")
[ "$COPRO" = 0 ] || SRCS+=("$HERE/copro-nodes.dtsi")
SRCS+=(${DTSI[@]+"${DTSI[@]}"})
for f in "${SRCS[@]}"; do [ -f "$f" ] || die "no such file: $f"; done
# one cpp run over all appended sources: macros of the prelude are visible to the others
# (macOS host: /usr/bin/cpp does not take -x assembler-with-cpp - "no input files" - so clang's cc -E)
CPP=(cpp); [ "$(uname -s)" != Darwin ] || CPP=(cc -E)
cat "${SRCS[@]}" > "$B/virt-append.src.dtsi"
"${CPP[@]}" -nostdinc -undef -x assembler-with-cpp -P ${DEFS[@]+"${DEFS[@]}"} "$B/virt-append.src.dtsi" > "$B/virt-append.pp.dtsi"
{
  cat "$B/virt-base.dts"
  echo
  echo "/* ======== appended by make-virt-dtb.sh: ${SRCS[*]##*/} ======== */"
  cat "$B/virt-append.pp.dtsi"
} > "$B/virt-copro.dts"

# Stock node names/properties are kept verbatim, so the style checks dtc applies to new
# mainline bindings do not apply; real errors still stop the build.
NOWARN=(unit_address_vs_reg unit_address_format simple_bus_reg reg_format avoid_default_addr_size
        avoid_unnecessary_addr_size pci_bridge pci_device_reg pci_device_bus_num node_name_chars_strict
        property_name_chars_strict interrupt_provider unique_unit_address gpios_property
        ranges_format clocks_property)
WFLAGS=(); for w in "${NOWARN[@]}"; do WFLAGS+=(-W "no-$w"); done
if ! dtc -@ -I dts -O dtb "${WFLAGS[@]}" -o "$OUT" "$B/virt-copro.dts" 2>"$B/dtc.log"; then
  cat "$B/dtc.log" >&2; die "dtc failed (see $B/virt-copro.dts)"
fi
[ ! -s "$B/dtc.log" ] || { log "dtc messages:"; sed 's/^/    /' "$B/dtc.log" >&2; }
dtc -q -I dtb -O dts -o "$B/virt-copro.out.dts" "$OUT"
python3 "$HERE/dtdiff.py" "$B/virt-base.dtb" "$OUT" > "$B/added.txt" || true
rm -f "$B/virt-base.dtb"       # 1 MiB of padding; virt-base.dts keeps its content

printf -- '-machine %s -cpu %s -smp %s -m %s\n' "$MACHINE" "$CPU" "$SMP" "$MEM" > "$OUT.args"
"$QEMU_BIN" --version | head -1 > "$OUT.qemu"
{
  echo "qemu:    $("$QEMU_BIN" --version | head -1)"
  echo "options: $(cat "$OUT.args")${EXTRA[*]:+ (dump only: ${EXTRA[*]})}"
  echo "defines: ${DEFS[*]:-(none)}"
  echo "sources: ${SRCS[*]}"
  echo "sha256:  $(sha256sum "$OUT" | cut -d' ' -f1)  $(basename "$OUT")  ($(wc -c < "$OUT" | tr -d " ") bytes)"
  echo "delta vs machine-generated DTB: $(grep -c '^+node' "$B/added.txt" || true) subtree(s) added," \
       "$(grep -c '^[+~-]prop' "$B/added.txt" || true) propert(y/ies) changed on existing nodes," \
       "$(grep -c '^-node' "$B/added.txt" || true) node(s) removed"
} | tee "$B/summary.txt" >&2
log "wrote $OUT (intermediates in $B)"
