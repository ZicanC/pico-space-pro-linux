#!/usr/bin/env python3
"""Annotate llvm-objdump output: resolve adrp+add string refs and bl targets to names."""
import sys, re, struct, subprocess
OD = "/Library/Developer/CommandLineTools/usr/bin/llvm-objdump"
path, start, stop = sys.argv[1], sys.argv[2], sys.argv[3]
syms = {}
for a in sys.argv[4:]:
    p = a.split(None, 1)
    if len(p) == 2: syms[p[0].lower()] = p[1]
d = open(path, "rb").read()
# map vaddr -> file offset via program headers
phoff, = struct.unpack_from("<Q", d, 0x20); phnum, = struct.unpack_from("<H", d, 0x38)
loads = []
for i in range(phnum):
    t, f, off, va, pa, fs, ms, al = struct.unpack_from("<IIQQQQQQ", d, phoff + i*56)
    if t == 1: loads.append((va, off, fs))
def cstr(va):
    for v, o, fs in loads:
        if v <= va < v + fs:
            p = o + va - v; e = d.find(b"\0", p, p + 200)
            s = d[p:e if e > 0 else p + 80]
            if s and all(32 <= c < 127 or c in (9, 10) for c in s):
                return s.decode()
    return None
out = subprocess.run([OD, "-d", "--no-show-raw-insn", f"--start-address={start}", f"--stop-address={stop}", path],
                     capture_output=True, text=True).stdout.splitlines()[6:]
page = {}
for l in out:
    m = re.match(r"\s*([0-9a-f]+):\s+(\S+)\s+(.*)", l)
    if not m: print(l); continue
    addr, op, args = m.groups(); note = ""
    if op == "adrp":
        r, imm = re.match(r"(x\d+), 0x([0-9a-f]+)", args).groups(); page[r] = int(imm, 16)
    elif op == "add" and (mm := re.match(r"(x\d+), (x\d+), #0x([0-9a-f]+)$", args)) and mm.group(2) in page:
        va = page[mm.group(2)] + int(mm.group(3), 16); s = cstr(va)
        note = f'  ; "{s[:90]}"' if s else f"  ; {va:#x}"
    elif op == "bl" and (mm := re.match(r"0x([0-9a-f]+)", args)):
        n = syms.get(mm.group(1).lstrip("0")) if syms else None
        if n: note = f"  ; -> {n}"
    print(f"{addr}: {op:7} {args}{note}")
