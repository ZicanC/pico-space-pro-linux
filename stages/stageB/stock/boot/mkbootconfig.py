#!/usr/bin/env python3
"""Append a bootconfig block to an initramfs (the layout Linux expects, see
Documentation/admin-guide/bootconfig.rst):

    [initrd][bootconfig text][padding to 4 bytes][size u32 LE][checksum u32 LE]["#BOOTCONFIG\\n"]

usage: mkbootconfig.py INITRD_IN INITRD_OUT 'key = value' ['key2 = value2' ...]
"""
import struct
import sys

src, dst, *entries = sys.argv[1:]
data = ("\n".join(entries) + "\n").encode() + b"\0"
data += b"\0" * (-len(data) % 4)
trailer = struct.pack("<II", len(data), sum(data) & 0xFFFFFFFF) + b"#BOOTCONFIG\n"
with open(src, "rb") as f:
    initrd = f.read()
with open(dst, "wb") as f:
    f.write(initrd + data + trailer)
