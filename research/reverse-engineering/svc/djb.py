import sys,re
# usage: djb.py <elf> hexhash...
d=open(sys.argv[1],'rb').read()
want={int(h,16)&0xffffffff for h in sys.argv[2:]}
for m in re.finditer(rb'[\x20-\x7e]{3,}',d):
    s=m.group()
    for i in range(len(s)):  # also suffixes
        t=s[i:]; h=5381
        for c in t: h=(h*33+c)&0xffffffff
        if h in want: print(hex(h), t.decode()); want.discard(h)
print('missing',[hex(x) for x in want])
