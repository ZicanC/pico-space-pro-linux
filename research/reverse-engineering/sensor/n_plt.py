#!/usr/bin/env python3
"""n_plt.py <elf>: print 'addr name' for PLT stubs (aarch64, .rela.plt order) and defined dynsyms."""
import sys,struct
d=open(sys.argv[1],'rb').read()
shoff,=struct.unpack_from("<Q",d,0x28); es,n,sx=struct.unpack_from("<HHH",d,0x3a)
sh=[struct.unpack_from("<IIQQQQIIQQ",d,shoff+i*es) for i in range(n)]
so=sh[sx][4]
S={}
for s in sh:
    S[d[so+s[0]:d.find(b"\0",so+s[0])].decode()]=s
dyn=S['.dynsym']; ds=S['.dynstr'][4]
def sym(i):
    nm,info,oth,shn,val,sz=struct.unpack_from("<IBBHQQ",d,dyn[4]+i*24)
    return d[ds+nm:d.find(b"\0",ds+nm)].decode(),val
for i in range(dyn[5]//24):
    nm,val=sym(i)
    if val: print("%x %s"%(val,nm))
if '.rela.plt' in S and '.plt' in S:
    rp=S['.rela.plt']; plt=S['.plt'][3]
    cnt=rp[5]//24; esz=(S['.plt'][5]-0x20)//cnt
    for i in range(cnt):
        off,info,add=struct.unpack_from("<QQq",d,rp[4]+i*24)
        print("%x %s@plt"%(plt+0x20+i*esz,sym(info>>32)[0]))
