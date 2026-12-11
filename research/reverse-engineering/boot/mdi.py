#!/usr/bin/env python3
"""Extract .gnu_debugdata (xz MiniDebugInfo) from an Android ELF."""
import sys, struct, lzma
d = open(sys.argv[1], "rb").read()
shoff, = struct.unpack_from("<Q", d, 0x28); n, ix = struct.unpack_from("<HH", d, 0x3C)
secs = [struct.unpack_from("<IIQQQQIIQQ", d, shoff + i*64) for i in range(n)]
so = secs[ix][4]
for s in secs:
    if d[so+s[0]:d.index(b"\0", so+s[0])] == b".gnu_debugdata":
        open(sys.argv[2], "wb").write(lzma.decompress(d[s[4]:s[4]+s[5]]))
