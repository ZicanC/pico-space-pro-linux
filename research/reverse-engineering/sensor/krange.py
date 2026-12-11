#!/usr/bin/env python3
"""Annotated disassembly of a .ko by symbol name, using the symbol table for the address range."""
import sys, re, subprocess, struct
OD = "/Library/Developer/CommandLineTools/usr/bin/llvm-objdump"
ko, fn = sys.argv[1], sys.argv[2]
d = open(ko, "rb").read()
shoff, = struct.unpack_from("<Q", d, 0x28); n, ix = struct.unpack_from("<HH", d, 0x3C)
secs = [struct.unpack_from("<IIQQQQIIQQ", d, shoff + i*64) for i in range(n)]
so = secs[ix][4]; nm = lambda o: d[so+o:d.index(b"\0", so+o)].decode()
sec = {nm(s[0]): s for s in secs}
syms = subprocess.run(["nm", "-n", ko], capture_output=True, text=True).stdout.split("\n")
addrs = sorted({int(l.split()[0], 16) for l in syms if re.match(r"[0-9a-f]+ [tT] ", l)})
start = next(int(l.split()[0], 16) for l in syms if l.endswith(" " + fn) and re.match(r"[0-9a-f]+ [tT] ", l))
stop = next((a for a in addrs if a > start), start + 0x4000)
def rostr(sn, off):
    s = sec.get(sn)
    if not s: return None
    p = s[4] + off; return d[p:d.index(b"\0", p)].decode(errors="replace")
out = subprocess.run([OD, "-d", "-r", "--no-show-raw-insn", f"--start-address={start:#x}", f"--stop-address={stop:#x}", ko], capture_output=True, text=True).stdout
for l in out.splitlines():
    m = re.search(r"R_AARCH64_(\w+)\s+(\S+)", l)
    if m:
        k, t = m.groups(); mm = re.match(r"(\.rodata[\w.]*)\+0x([0-9a-f]+)", t)
        if k.startswith("ADD_ABS") and mm:
            s = rostr(mm.group(1), int(mm.group(2), 16))
            if s: print(f'\t\t; "{s.strip()[:100]}"')
        elif k in ("CALL26", "JUMP26"): print(f"\t\t; -> {t}")
        continue
    if re.match(r"\s+[0-9a-f]+:", l) and not re.search(r"\b(hint|nop)\b", l): print(l.rstrip())
