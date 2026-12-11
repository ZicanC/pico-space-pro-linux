#!/usr/bin/env python3
"""xref.py <elf> <funcs-file> <string>... : list functions that reference each string (adrp+add)."""
import sys, re, struct, subprocess, bisect
p, ff = sys.argv[1], sys.argv[2]; wants = sys.argv[3:]
d = open(p, "rb").read()
phoff, = struct.unpack_from("<Q", d, 0x20); phnum, = struct.unpack_from("<H", d, 0x38)
loads = [struct.unpack_from("<IIQQQQQQ", d, phoff+i*56) for i in range(phnum)]
def va_of(off):
    for t,f,o,v,pa,fs,ms,a in loads:
        if t == 1 and o <= off < o+fs: return v + off - o
targets = {}
for w in wants:
    b = w.encode(); start = 0
    while True:
        o = d.find(b + b"\0", start)
        if o < 0: break
        if o == 0 or d[o-1] == 0: targets[va_of(o)] = w
        start = o + 1
funcs = sorted((int(l.split()[0], 16), l.split()[1]) for l in open(ff) if len(l.split()) == 2)
fa = [f[0] for f in funcs]
out = subprocess.run(["/Library/Developer/CommandLineTools/usr/bin/llvm-objdump", "-d", "--no-show-raw-insn", p], capture_output=True, text=True).stdout
page = {}; res = {}
for l in out.splitlines():
    m = re.match(r"\s*([0-9a-f]+):\s+(\S+)\s+(.*)", l)
    if not m: continue
    a, op, args = m.groups()
    if op == "adrp":
        mm = re.match(r"(x\d+), 0x([0-9a-f]+)", args)
        if mm: page[mm.group(1)] = int(mm.group(2), 16)
    elif op == "add":
        mm = re.match(r"(x\d+), (x\d+), #0x([0-9a-f]+)$", args)
        if mm and mm.group(2) in page:
            va = page[mm.group(2)] + int(mm.group(3), 16)
            if va in targets:
                i = bisect.bisect_right(fa, int(a, 16)) - 1
                res.setdefault(targets[va], set()).add((funcs[i][1] if i >= 0 else "?", a))
for w in wants:
    for fn, a in sorted(res.get(w, [])): print(f"{w}\t{a}\t{fn}")
