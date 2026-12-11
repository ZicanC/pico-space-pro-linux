#!/usr/bin/env python3
"""Tiny AArch64 emulator for immediate stores to the stack: mov/movk/movz/orr-imm, str/strb/strh/stp/stur to [sp,#off].
usage: stackemu.py <elf> <start> <stop>  -> prints reconstructed stack bytes as strings + u32 values."""
import sys, re, subprocess
OD = "/Library/Developer/CommandLineTools/usr/bin/llvm-objdump"
p, start, stop = sys.argv[1], sys.argv[2], sys.argv[3]
out = subprocess.run([OD, "-d", "--no-show-raw-insn", f"--start-address={start}", f"--stop-address={stop}", p], capture_output=True, text=True).stdout
R = {}; mem = {}
def val(r):
    r = r.replace("w", "x")
    return 0 if r in ("xzr",) else R.get(r, None)
def store(off, v, n):
    for i in range(n): mem[off+i] = (v >> (8*i)) & 0xff
for l in out.splitlines():
    m = re.match(r"\s*[0-9a-f]+:\s+(\S+)\s+(.*)", l)
    if not m: continue
    op, a = m.groups(); a = a.split("//")[0].strip()
    if op in ("mov", "movz") and (mm := re.match(r"([wx]\d+), #(-?0x[0-9a-f]+|-?\d+)$", a)):
        R[mm.group(1).replace("w","x")] = int(mm.group(2), 0) & ((1<<64)-1) if mm.group(1)[0]=="x" else int(mm.group(2),0) & 0xffffffff
    elif op == "movk" and (mm := re.match(r"([wx]\d+), #(0x[0-9a-f]+|\d+)(, lsl #(\d+))?", a)):
        r = mm.group(1).replace("w","x"); sh = int(mm.group(4) or 0); v = R.get(r, 0)
        R[r] = (v & ~(0xffff << sh)) | (int(mm.group(2), 0) << sh)
    elif op in ("str", "stur", "strb", "strh") and (mm := re.match(r"([wx]\d+|[wx]zr), \[sp(, #(0x[0-9a-f]+|\d+))?\]$", a)):
        v = val(mm.group(1)); off = int(mm.group(3) or "0", 0)
        if v is None: continue
        n = {"strb":1, "strh":2}.get(op, 8 if mm.group(1)[0]=="x" else 4)
        store(off, v, n)
    elif op == "stp" and (mm := re.match(r"([wx]\d+|[wx]zr), ([wx]\d+|[wx]zr), \[sp(, #(0x[0-9a-f]+|\d+))?\]$", a)):
        n = 8 if mm.group(1)[0]=="x" else 4; off = int(mm.group(4) or "0", 0)
        for i, r in enumerate((mm.group(1), mm.group(2))):
            v = val(r)
            if v is not None: store(off + i*n, v, n)
if not mem: sys.exit()
lo, hi = min(mem), max(mem)
buf = bytes(mem.get(i, 0) for i in range(lo, hi+1))
for m in re.finditer(rb"[ -~]{3,}", buf): print(f"str  sp+{lo+m.start():#06x}: {m.group().decode()}")
for o in range(lo - lo%4, hi, 4):
    if all((o+i) in mem for i in range(4)):
        v = int.from_bytes(buf[o-lo:o-lo+4], "little")
        if 0x1000 <= v <= 0x10ff: print(f"u32  sp+{o:#06x}: {v:#x}")
