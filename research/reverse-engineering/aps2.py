#!/usr/bin/env python3
"""Decode Android APS2 packed relocations; print {offset: (type, symname, addend)} for queried offsets."""
import sys, struct
def sleb(b, i):
    r = 0; s = 0
    while True:
        x = b[i]; i += 1; r |= (x & 0x7f) << s; s += 7
        if not x & 0x80:
            if x & 0x40: r -= 1 << s
            return r, i
def decode(p):
    d = open(p, "rb").read()
    shoff, = struct.unpack_from("<Q", d, 0x28); n, ix = struct.unpack_from("<HH", d, 0x3C)
    secs = [struct.unpack_from("<IIQQQQIIQQ", d, shoff + i*64) for i in range(n)]
    dynsym = [s for s in secs if s[1] == 11][0]; dynstr = secs[dynsym[6]]
    def sname(i):
        st_name, = struct.unpack_from("<I", d, dynsym[4] + i*24)
        return d[dynstr[4]+st_name:d.index(b"\0", dynstr[4]+st_name)].decode()
    out = {}
    for s in secs:
        if s[1] not in (0x60000002, 0x60000001): continue
        b = d[s[4]:s[4]+s[5]]; assert b[:4] == b"APS2"; i = 4
        count, i = sleb(b, i); off, i = sleb(b, i); info = 0; addend = 0
        while count > 0:
            gsize, i = sleb(b, i); gflags, i = sleb(b, i)
            if gflags & 2: gdelta, i = sleb(b, i)
            if gflags & 1: info, i = sleb(b, i)
            if (gflags & 8) and (gflags & 4): ad, i = sleb(b, i); addend += ad
            elif not (gflags & 8): addend = 0
            for _ in range(gsize):
                if gflags & 2: off += gdelta
                else: dd, i = sleb(b, i); off += dd
                if not (gflags & 1): info, i = sleb(b, i)
                if (gflags & 8) and not (gflags & 4): ad, i = sleb(b, i); addend += ad
                t = info & 0xffffffff; sym = info >> 32
                out[off] = (t, sname(sym) if sym else None, addend)
            count -= gsize
    return out
if __name__ == "__main__":
    rel = decode(sys.argv[1])
    for a in sys.argv[2:]:
        o = int(a, 16); print(hex(o), rel.get(o))
