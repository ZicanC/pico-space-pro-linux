#!/usr/bin/env python3
"""Stack reconstruction with immediates and rodata vector loads (ldr q/d from adrp page) + str/stp to [sp].
usage: stackemu2.py <elf> <start> <stop>"""
import sys, re, struct, subprocess
OD = "/Library/Developer/CommandLineTools/usr/bin/llvm-objdump"
p, start, stop = sys.argv[1:4]; d = open(p, "rb").read()
phoff, = struct.unpack_from("<Q", d, 0x20); phnum, = struct.unpack_from("<H", d, 0x38)
loads = [struct.unpack_from("<IIQQQQQQ", d, phoff+i*56) for i in range(phnum)]
def off(va):
    for t,f,o,v,pa,fs,ms,a in loads:
        if t == 1 and v <= va < v+fs: return o + va - v
out = subprocess.run([OD, "-d", "--no-show-raw-insn", f"--start-address={start}", f"--stop-address={stop}", p], capture_output=True, text=True).stdout
R = {}; V = {}; pg = {}; mem = {}
def st(o, b):
    for i, x in enumerate(b): mem[o+i] = x
for l in out.splitlines():
    m = re.match(r"\s*([0-9a-f]+):\s+(\S+)\s+(.*)", l)
    if not m: continue
    a, op, args = m.groups(); args = args.split("//")[0].split("<")[0].strip()
    if op == "adrp" and (mm := re.match(r"(x\d+), 0x([0-9a-f]+)", args)): pg[mm.group(1)] = int(mm.group(2), 16); continue
    if op == "adr" and (mm := re.match(r"(x\d+), 0x([0-9a-f]+)", args)): R[mm.group(1)] = int(mm.group(2), 16); continue
    if op in ("mov", "movz") and (mm := re.match(r"([wx])(\d+), #(-?0x[0-9a-f]+|-?\d+)$", args)):
        R["x"+mm.group(2)] = int(mm.group(3), 0) & (0xffffffff if mm.group(1)=="w" else (1<<64)-1); continue
    if op == "movk" and (mm := re.match(r"[wx](\d+), #(0x[0-9a-f]+|\d+)(, lsl #(\d+))?", args)):
        r = "x"+mm.group(1); sh = int(mm.group(4) or 0); R[r] = (R.get(r,0) & ~(0xffff<<sh)) | (int(mm.group(2),0)<<sh); continue
    if op in ("ldr", "ldur") and (mm := re.match(r"([qdsxw])(\d+), \[(x\d+), #(0x[0-9a-f]+|\d+)\]$", args)) and mm.group(3) in pg:
        n = {"q":16,"d":8,"s":4,"x":8,"w":4}[mm.group(1)]; va = pg[mm.group(3)] + int(mm.group(4), 0); o = off(va)
        if o is None: continue
        b = d[o:o+n]
        if mm.group(1) in "qds": V[mm.group(2)] = b
        else: R["x"+mm.group(2)] = int.from_bytes(b, "little")
        continue
    if op in ("str", "stur") and (mm := re.match(r"([qdxw])(\d+|zr), \[x21(, #(0x[0-9a-f]+|\d+))?\]$", args)):
        o = int(mm.group(4) or "0", 0); k = mm.group(1); r = mm.group(2)
        if k in "qd" and r in V: st(o, V[r][:16 if k=="q" else 8])
        elif k in "xw":
            v = 0 if r == "zr" else R.get("x"+r)
            if v is not None: st(o, v.to_bytes(8 if k=="x" else 4, "little"))
        continue
    if op == "stp" and (mm := re.match(r"([qdxw])(\d+|zr), [qdxw](\d+|zr), \[x21(, #(0x[0-9a-f]+|\d+))?\]$", args)):
        k = mm.group(1); n = {"q":16,"d":8,"x":8,"w":4}[k]; o = int(mm.group(5) or "0", 0)
        for i, r in enumerate((mm.group(2), mm.group(3))):
            if k in "qd":
                if r in V: st(o+i*n, V[r][:n])
            else:
                v = 0 if r == "zr" else R.get("x"+r)
                if v is not None: st(o+i*n, v.to_bytes(n, "little"))
lo, hi = min(mem), max(mem); buf = bytes(mem.get(i, 0) for i in range(lo, hi+1))
for o in range(lo - lo % 0x40, hi, 0x40):
    chunk = bytes(mem.get(i, 0) for i in range(o, o+0x40))
    if not any(chunk): continue
    s = re.findall(rb"[ -~]{4,}", chunk)
    u = [int.from_bytes(chunk[i:i+4], "little") for i in range(0, 0x40, 4)]
    print(f"sp+{o:#05x}: {[x.decode() for x in s]}  {' '.join(f'{x:x}' for x in u)}")
