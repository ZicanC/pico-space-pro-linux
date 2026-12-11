#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Write a gzip-compressed newc initramfs from a gen_init_cpio-style spec (no root needed).

  mkcpio.py OUT.cpio.gz SPEC

SPEC lines (like usr/gen_init_cpio):
  dir   <name> <mode>
  file  <name> <source> <mode>
  slink <name> <target> <mode>
  nod   <name> <mode> <c|b> <major> <minor>
Owner is always 0:0, mtime 0 (reproducible archives).
"""
import gzip
import os
import stat
import sys


def entry(out, ino, name, mode, data=b"", rdev=(0, 0), nlink=1):
    name_b = name.lstrip("/").encode() + b"\0"
    hdr = "070701" + "".join("%08X" % v for v in (
        ino, mode, 0, 0, nlink, 0, len(data), 0, 0, rdev[0], rdev[1], len(name_b), 0))
    out.write(hdr.encode() + name_b)
    out.write(b"\0" * ((4 - (110 + len(name_b)) % 4) % 4))
    out.write(data)
    out.write(b"\0" * ((4 - len(data) % 4) % 4))


def main():
    out_path, spec = sys.argv[1], sys.argv[2]
    buf = open(out_path + ".tmp", "wb")
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as gz:
        ino = 721
        for line in open(spec):
            f = line.split()
            if not f or f[0].startswith("#"):
                continue
            ino += 1
            kind = f[0]
            if kind == "dir":
                entry(gz, ino, f[1], stat.S_IFDIR | int(f[2], 8), nlink=2)
            elif kind == "file":
                entry(gz, ino, f[1], stat.S_IFREG | int(f[3], 8), open(f[2], "rb").read())
            elif kind == "slink":
                entry(gz, ino, f[1], stat.S_IFLNK | int(f[3], 8), f[2].encode())
            elif kind == "nod":
                t = stat.S_IFCHR if f[3] == "c" else stat.S_IFBLK
                entry(gz, ino, f[1], t | int(f[2], 8), rdev=(int(f[4]), int(f[5])))
            else:
                sys.exit("mkcpio: bad spec line: " + line)
        entry(gz, 0, "TRAILER!!!", 0)
    buf.close()
    os.replace(out_path + ".tmp", out_path)


if __name__ == "__main__":
    main()
