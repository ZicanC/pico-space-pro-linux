#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# build-initramfs.sh - common test initramfs for stage B (stock GKI and mainline kernels).
#
#   build-initramfs.sh -o OUT.cpio.gz [-m MODULES.list] [-p PAYLOAD_DIR]
#                      [-L ELF]... [-B ELF]... [-c gzip|lz4|none]
#
#   -o OUT       output file.  Must be under <stageb>/out/ when it contains
#                stock modules (vendor binaries may only live there).
#   -m LIST      modules to load, one per line, in load order:
#                    <path to .ko> [insmod parameters ...]
#                '#' starts a comment.  Paths are container paths:
#                    /fwfs/...   stock vendor_dlkm / system_dlkm (read-only mount)
#                    /fw/...     stock boot images, e.g. the vendor_boot ramdisk
#                    /stageb/... anything under stageb-qemu (own builds)
#                a relative path is taken relative to /stageb.
#   -p DIR       directory copied to /payload; /payload/run.sh is run after the
#                modules were loaded.  A /payload/lib directory may hold a glibc
#                dynamic loader + libraries (see -L); dynamic programs then run as
#                  /payload/lib/ld-linux-aarch64.so.1 --library-path /payload/lib PROG
#                or "psl-dynrun PROG".
#   -L ELF       (repeatable) copy the shared-library closure of the dynamically
#                linked aarch64 ELF (glibc loader + every library "ldd" resolves in
#                the psl-stageb-base container, i.e. Debian trixie) into
#                /payload/lib.  The ELF itself is not copied.
#   -B ELF       (repeatable) like -L, and also copy ELF to /payload/bin/.
#                ELF for -L/-B: a host path below stageb-qemu, or a container path
#                such as /usr/bin/strace.
#   -c FORMAT    compression: gzip (default), lz4 (legacy frame), none.
#
# Reproducible: SOURCE_DATE_EPOCH (default 1700000000) is every mtime; names are
# sorted, cpio runs with --reproducible (inode/device numbers renumbered) and
# --owner 0:0, gzip -n.  The same inputs give a byte-identical OUT; its sha256 is
# printed in the last log line.
#
# The image contains: busybox-static with all applet links, /bin/kmodload
# (kmodload.c), /init (init), /bin/psl-state, /bin/psl-pci, /bin/psl-waitfor,
# /bin/psl-dynrun, /modules/NNN-<name>.ko plus /modules/modules.list, /payload,
# and /lib/ld-linux-aarch64.so.1 -> /payload/lib/ld-linux-aarch64.so.1 when the
# payload has that loader.  See the header of "init" for what happens at boot
# (resident "mdev -d", psl.* kernel command line options).
#
# Can be started on the macOS host (re-executes itself in the psl-stageb-base
# container through env.sh's drun; then -o/-m/-p must be below stageb-qemu) or
# directly inside that container.
#
# The staging tree lives in the container's private /tmp and is removed on exit;
# the only persistent copy of the modules is inside OUT.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() { sed -n '3,40p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

OUT="" MODLIST="" PAYLOAD="" COMPRESS=gzip
LIBELF=() BINELF=()
while getopts "o:m:p:c:L:B:h" opt; do
  case "$opt" in
    o) OUT=$OPTARG ;;
    m) MODLIST=$OPTARG ;;
    p) PAYLOAD=$OPTARG ;;
    c) COMPRESS=$OPTARG ;;
    L) LIBELF+=("$OPTARG") ;;
    B) BINELF+=("$OPTARG") ;;
    h) usage 0 ;;
    *) usage 2 ;;
  esac
done
[ -n "$OUT" ] || usage 2

# ---------------------------------------------------------------- host side
if [ ! -e /.dockerenv ]; then
  # shellcheck source=../env.sh
  source "$HERE/../env.sh"
  # host path below stageb-qemu -> path of the same file inside the container
  to_container() {
    local p
    case "$1" in /*) p=$1 ;; *) p=$PWD/$1 ;; esac
    p="$(cd "$(dirname "$p")" && pwd)/$(basename "$p")"
    case "$p" in
      "$STAGEB_DIR"/*) echo "/stageb/${p#"$STAGEB_DIR"/}" ;;
      *) die "路径必须在 $STAGEB_DIR 之下: $1" ;;
    esac
  }
  # -L/-B: host path below stageb-qemu -> /stageb/...; anything else is a container path
  elf_to_container() {
    case "$1" in
      "$STAGEB_DIR"/*) echo "/stageb/${1#"$STAGEB_DIR"/}" ;;
      /*) echo "$1" ;;
      *) to_container "$1" ;;
    esac
  }
  mkdir -p "$(dirname "$OUT")"
  args=(-o "$(to_container "$OUT")" -c "$COMPRESS")
  [ -n "$MODLIST" ] && args+=(-m "$(to_container "$MODLIST")")
  [ -n "$PAYLOAD" ] && args+=(-p "$(to_container "$PAYLOAD")")
  for e in ${LIBELF[@]+"${LIBELF[@]}"}; do args+=(-L "$(elf_to_container "$e")"); done
  for e in ${BINELF[@]+"${BINELF[@]}"}; do args+=(-B "$(elf_to_container "$e")"); done
  drun -e SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-1700000000}" -- /stageb/initramfs/build-initramfs.sh "${args[@]}"
  exit $?
fi

# ----------------------------------------------------------- container side
log() { printf '[initramfs] %s\n' "$*" >&2; }
die() { log "error: $*"; exit 1; }
: "${SOURCE_DATE_EPOCH:=1700000000}"
export LC_ALL=C

BUSYBOX=$(command -v busybox) || die "busybox not found"
file -L "$BUSYBOX" | grep -q 'statically linked' || die "$BUSYBOX is not static"

stage=$(mktemp -d /tmp/psl-initramfs.XXXXXX)
trap 'rm -rf "$stage"' EXIT
umask 022

mkdir -p "$stage"/{bin,dev,proc,sys,run,tmp,etc,modules,payload}
cp "$BUSYBOX" "$stage/bin/busybox"
for applet in $("$BUSYBOX" --list); do
  [ "$applet" = busybox ] || ln -s busybox "$stage/bin/$applet"
done
gcc -static -Os -Wall -Wextra -o "$stage/bin/kmodload" "$HERE/kmodload.c"
strip "$stage/bin/kmodload"
install -m 0755 "$HERE/init" "$stage/init"
for t in psl-state psl-pci psl-waitfor psl-dynrun; do
  install -m 0755 "$HERE/$t" "$stage/bin/$t"
done
# The kernel opens /dev/console for PID 1 before /init has mounted anything.
mknod -m 600 "$stage/dev/console" c 5 1
mknod -m 666 "$stage/dev/null" c 1 3

# modules: copy in list order as NNN-<basename>, write the in-image list
: > "$stage/modules/modules.list"
n=0
if [ -n "$MODLIST" ]; then
  [ -f "$MODLIST" ] || die "module list not found: $MODLIST"
  while read -r path params || [ -n "$path" ]; do
    case "$path" in ''|'#'*) continue ;; esac
    case "$path" in /*) src=$path ;; *) src=/stageb/$path ;; esac
    [ -f "$src" ] || die "module not found: $src (from $MODLIST)"
    # stock (vendor) binaries may only end up below /stageb/out (never distributed)
    case "$src" in
      /fw/*|/fwfs/*) case "$(realpath -m "$OUT")" in /stageb/out/*) ;; *) die "$OUT would contain the stock module $src: write it below /stageb/out" ;; esac ;;
    esac
    n=$((n + 1))
    dst=$(printf '%03d-%s' "$n" "$(basename "$src")")
    cp "$src" "$stage/modules/$dst"
    printf '%s\t%s\t%s\t%s\t%s\n' "$dst" "$(stat -c %s "$src")" \
      "$(sha256sum "$src" | cut -c1-16)" "$src" "$params" >> "$stage/modules/modules.list"
  done < "$MODLIST"
fi

if [ -n "$PAYLOAD" ]; then
  [ -d "$PAYLOAD" ] || die "payload directory not found: $PAYLOAD"
  cp -a "$PAYLOAD"/. "$stage/payload/"
fi

# -L / -B: glibc loader + shared-library closure into /payload/lib
add_closure() {
  local elf=$1 line lib nlib=0
  [ -f "$elf" ] || die "ELF not found: $elf"
  file -L "$elf" | grep -q 'ELF 64-bit LSB .*ARM aarch64' || die "$elf is not an aarch64 ELF"
  if ! file -L "$elf" | grep -q 'dynamically linked'; then
    log "$elf is statically linked: no libraries needed"
    return 0
  fi
  mkdir -p "$stage/payload/lib"
  while read -r line; do
    # "libc.so.6 => /lib/aarch64-linux-gnu/libc.so.6 (0x...)" | "/lib/ld-linux-aarch64.so.1 (0x...)" | "linux-vdso.so.1 (0x...)"
    case "$line" in
      *'=> not found'*) die "$elf: unresolved library: $line" ;;
      *' => /'*) lib=${line#* => }; lib=${lib%% (*} ;;
      /*) lib=${line%% (*} ;;
      *) continue ;;
    esac
    cp -L "$lib" "$stage/payload/lib/$(basename "$lib")"
    nlib=$((nlib + 1))
  done < <(ldd "$elf" 2>&1)
  [ -f "$stage/payload/lib/ld-linux-aarch64.so.1" ] || die "$elf: ldd did not report ld-linux-aarch64.so.1"
  log "$elf: $nlib libraries -> /payload/lib"
}
for e in ${LIBELF[@]+"${LIBELF[@]}"}; do add_closure "$e"; done
for e in ${BINELF[@]+"${BINELF[@]}"}; do
  add_closure "$e"
  mkdir -p "$stage/payload/bin"
  cp -L "$e" "$stage/payload/bin/$(basename "$e")"
  chmod 0755 "$stage/payload/bin/$(basename "$e")"
done
# PT_INTERP of glibc programs (also of children a dynamic payload program executes)
if [ -f "$stage/payload/lib/ld-linux-aarch64.so.1" ]; then
  mkdir -p "$stage/lib"
  ln -s /payload/lib/ld-linux-aarch64.so.1 "$stage/lib/ld-linux-aarch64.so.1"
fi

# fixed mtimes, sorted names, renumbered inodes: same inputs give the same archive
find "$stage" -exec touch -h -d "@${SOURCE_DATE_EPOCH}" {} +
mkdir -p "$(dirname "$OUT")"
pack() { (cd "$stage" && find . -mindepth 1 -print0 | sort -z |
          cpio --null -o -H newc --owner 0:0 --reproducible --quiet); }
case "$COMPRESS" in
  gzip) pack | gzip -n -6 > "$OUT" ;;
  lz4)  pack | lz4 -l -9 -q > "$OUT" ;;   # the kernel only understands the legacy frame
  none) pack > "$OUT" ;;
  *) die "unknown compression: $COMPRESS" ;;
esac
log "wrote $OUT ($(stat -c %s "$OUT") bytes, sha256 $(sha256sum "$OUT" | cut -c1-16), $n modules, payload: ${PAYLOAD:-none}, libs: $( [ -d "$stage/payload/lib" ] && ls "$stage/payload/lib" | wc -l || echo 0), $COMPRESS, SOURCE_DATE_EPOCH=$SOURCE_DATE_EPOCH)"
