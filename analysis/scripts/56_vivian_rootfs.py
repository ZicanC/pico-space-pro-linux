#!/usr/bin/env python3
"""Usage: 56_vivian_rootfs.py <vivian_Image> <out_dir>

Extract the built-in initramfs (cpio newc) of the Vivian kernel Image produced by
55_vivian.py into <out_dir>. Regular files, directories and symlinks only;
device nodes are skipped. Read-only on the input.
"""
import os
import sys


def main():
    image, out = sys.argv[1], sys.argv[2]
    d = open(image, "rb").read()
    i = 0
    best = None
    while True:  # find the longest valid cpio archive
        i = d.find(b"070701", i)
        if i < 0:
            break
        j, n = i, 0
        try:
            while d[j:j + 6] == b"070701":
                f = [int(d[j + 6 + 8 * k:j + 14 + 8 * k], 16) for k in range(13)]
                name = d[j + 110:j + 110 + f[11] - 1]
                j = (j + 110 + f[11] + 3) & ~3
                if name == b"TRAILER!!!":
                    break
                j = (j + f[6] + 3) & ~3
                n += 1
        except ValueError:
            n = 0
        if n > 20 and (best is None or n > best[1]):
            best = (i, n)
        i = j if n > 20 else i + 6
    start, count = best
    os.makedirs(out, exist_ok=True)
    j = start
    files = links = dirs = 0
    while True:
        f = [int(d[j + 6 + 8 * k:j + 14 + 8 * k], 16) for k in range(13)]
        mode, size, nsz = f[1], f[6], f[11]
        name = d[j + 110:j + 110 + nsz - 1].decode(errors="replace")
        j = (j + 110 + nsz + 3) & ~3
        if name == "TRAILER!!!":
            break
        data = d[j:j + size]
        j = (j + size + 3) & ~3
        name = name.lstrip("./")
        if not name or ".." in name.split("/"):
            continue
        p = os.path.join(out, name)
        kind = mode & 0o170000
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if kind == 0o040000:
            os.makedirs(p, exist_ok=True)
            dirs += 1
        elif kind == 0o100000:
            with open(p, "wb") as fh:
                fh.write(data)
            os.chmod(p, (mode & 0o777) | 0o600)
            files += 1
        elif kind == 0o120000:
            if os.path.lexists(p):
                os.remove(p)
            os.symlink(data.decode(errors="replace"), p)
            links += 1
    print(f"initramfs @ {start:#x}: {count} entries -> {files} files, {dirs} dirs, {links} symlinks in {out}")


if __name__ == "__main__":
    main()
