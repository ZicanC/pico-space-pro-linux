#!/usr/bin/env python3
"""Disassemble one function of a relocatable .ko and inline string/call relocations."""
import sys, re, subprocess, struct
OD = "/Library/Developer/CommandLineTools/usr/bin/llvm-objdump"
ko, fn = sys.argv[1], sys.argv[2]
d = open(ko, "rb").read()
shoff, = struct.unpack_from("<Q", d, 0x28); n, ix = struct.unpack_from("<HH", d, 0x3C)
secs = [struct.unpack_from("<IIQQQQIIQQ", d, shoff + i*64) for i in range(n)]
so = secs[ix][4]; nm = lambda o: d[so+o:d.index(b"\0", so+o)].decode()
sec = {nm(s[0]): s for s in secs}
def rostr(secname, off):
    s = sec.get(secname)
    if not s: return None
    p = s[4] + off; e = d.index(b"\0", p); t = d[p:e]
    return t.decode(errors="replace") if t else None
out = subprocess.run([OD, "-d", "-r", "--no-show-raw-insn", f"--disassemble-symbols={fn}", ko], capture_output=True, text=True).stdout.splitlines()
pend = None
for l in out:
    m = re.search(r"R_AARCH64_(\w+)\s+(\S+)", l)
    if m:
        kind, tgt = m.groups()
        mm = re.match(r"(\.rodata[\w.]*)\+0x([0-9a-f]+)", tgt)
        if kind.startswith("ADD_ABS") and mm:
            st = rostr(mm.group(1), int(mm.group(2), 16))
            if st: print(f'\t\t; "{st.strip()[:100]}"')
        elif kind == "CALL26" or kind == "JUMP26":
            print(f"\t\t; -> {tgt}")
        continue
    if re.search(r"^\s+[0-9a-f]+:", l) and not re.search(r"\b(hint|paciasp|autiasp|nop)\b", l):
        print(l.rstrip())
