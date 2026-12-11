#!/usr/bin/env bash
# Build the smoke-test initramfs: busybox-static (from the tool image), barpoke (this
# directory, static musl build) and guest-init.sh as /init. Neither test kernel has
# devtmpfs, so the few device nodes are created here. Output: test/out/initramfs.cpio
# (uncompressed newc archive: works whatever decompressors the kernel was built with).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../env.sh
source "$HERE/../../env.sh"

OUT="$HERE/out/initramfs.cpio"
mkdir -p "$HERE/out"

# up to date?
if [ -s "$OUT" ] && [ "$OUT" -nt "$HERE/guest-init.sh" ] && [ "$OUT" -nt "$HERE/barpoke.c" ] \
   && [ "$OUT" -nt "${BASH_SOURCE[0]}" ]; then
  log "initramfs 已是最新: $OUT"
  exit 0
fi

read -r -d '' IN_CONTAINER <<'EOS' || true
set -euo pipefail
# container-local tmpdir: device nodes cannot be created on the macOS bind mount
T="$(mktemp -d)"
mkdir -p "$T"/bin "$T"/dev "$T"/proc "$T"/sys "$T"/tmp
cp /bin/busybox "$T/bin/busybox"
for a in $(/bin/busybox --list); do
  [ "$a" = busybox ] || ln -s busybox "$T/bin/$a"
done
musl-gcc -static -Os -s -Wall -Wextra -Werror -o "$T/bin/barpoke" /stageb/qemu/test/barpoke.c
install -m 0755 /stageb/qemu/test/guest-init.sh "$T/init"
mknod -m 600 "$T/dev/console" c 5 1
mknod -m 666 "$T/dev/null"    c 1 3
mknod -m 600 "$T/dev/mem"     c 1 1
mknod -m 600 "$T/dev/kmsg"    c 1 11
mknod -m 600 "$T/dev/ttyAMA0" c 204 64
# reproducible archive: fixed mtimes, sorted names, root ownership
find "$T" -exec touch -h -d @0 {} +
( cd "$T" && find . -print0 | LC_ALL=C sort -z \
    | cpio --null -o -H newc --reproducible --owner=0:0 --quiet ) > /stageb/qemu/test/out/initramfs.cpio
rm -rf "$T"
EOS

drun -- bash -c "$IN_CONTAINER"
log "initramfs: $OUT ($(wc -c < "$OUT" | tr -d ' ') 字节)"
