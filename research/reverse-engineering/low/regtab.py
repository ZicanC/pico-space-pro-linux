import sys, struct
ko, secname, base = sys.argv[1], sys.argv[2], int(sys.argv[3], 16)
d = open(ko, "rb").read()
shoff, = struct.unpack_from("<Q", d, 0x28); n, ix = struct.unpack_from("<HH", d, 0x3C)
secs = [struct.unpack_from("<IIQQQQIIQQ", d, shoff + i*64) for i in range(n)]
so = secs[ix][4]; nm = lambda o: d[so+o:d.index(b"\0", so+o)].decode()
byname = {nm(s[0]): (i, s) for i, s in enumerate(secs)}
idx, s = byname[secname]
# symtab for reloc names
symsec = [x for x in secs if x[1] == 2][0]; strsec = secs[symsec[6]]
def symname(i):
    st_name, info, other, shndx, val, size = struct.unpack_from("<IBBHQQ", d, symsec[4] + i*24)
    if st_name: return d[strsec[4]+st_name:d.index(b"\0", strsec[4]+st_name)].decode()
    return nm(secs[shndx][0]) if shndx < len(secs) else "?"
rel = {}
for rs in secs:
    if rs[1] == 4 and rs[7] == idx:
        for i in range(rs[5] // 24):
            off, info, add = struct.unpack_from("<QQq", d, rs[4] + i*24)
            rel[off] = (symname(info >> 32), add)
def rostr(sec, off):
    i, x = byname[sec]; p = x[4] + off; return d[p:d.index(b"\0", p)].decode(errors="replace")
for k in range(22):
    o = base + k*0x30; raw = d[s[4]+o:s[4]+o+0x30]
    q = struct.unpack("<QIIQQII", raw[:0x28]) if len(raw) >= 0x28 else None
    name = rel.get(o)
    nstr = rostr(name[0], name[1]) if name and name[0].startswith(".rodata") else name
    print(f"[{k:2d}] name={nstr!s:24} +08={q[1]:#x} bar={q[2]} off={q[3]:#012x} +18={q[4]:#x} size={q[5]:#x} +24={q[6]:#x}  raw28={raw[0x28:].hex()}")
