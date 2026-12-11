#!/usr/bin/env python3
"""kstr.py <ko> <objdump -dr file> [start_addr end_addr] : inline .rodata strings for relocations."""
import sys, re, struct
ko=sys.argv[1]; d=open(ko,'rb').read()
shoff,=struct.unpack_from("<Q",d,0x28); n,ix=struct.unpack_from("<HH",d,0x3C)
secs=[struct.unpack_from("<IIQQQQIIQQ",d,shoff+i*64) for i in range(n)]
so=secs[ix][4]; nm=lambda o:d[so+o:d.index(b"\0",so+o)].decode()
sec={nm(s[0]):s for s in secs}
def rs(s,off):
    if s not in sec: return None
    p=sec[s][4]+off; e=d.index(b"\0",p); return d[p:e].decode(errors='replace')
lo=int(sys.argv[3],16) if len(sys.argv)>3 else 0; hi=int(sys.argv[4],16) if len(sys.argv)>4 else 1<<64
for l in open(sys.argv[2]):
    m=re.match(r"\s*([0-9a-f]+):",l)
    if m:
        a=int(m.group(1),16)
        if not(lo<=a<hi): continue
    elif not (lo==0): 
        pass
    m2=re.search(r"R_AARCH64_ADD_ABS_LO12_NC\s+(\.rodata[\w.]*)\+0x([0-9a-f]+)",l)
    if m2:
        s=rs(m2.group(1),int(m2.group(2),16)); print('\t\t; "%s"'%(s or '')[:110].replace('\n',' ')); continue
    if 'R_AARCH64_ADR_PREL_PG_HI21' in l: continue
    sys.stdout.write(l)
