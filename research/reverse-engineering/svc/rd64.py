import sys,struct
d=open(sys.argv[1],'rb').read()
phoff,=struct.unpack_from("<Q",d,0x20);n,=struct.unpack_from("<H",d,0x38)
L=[]
for i in range(n):
  t,f,off,va,pa,fs,ms,al=struct.unpack_from("<IIQQQQQQ",d,phoff+i*56)
  if t==1: L.append((va,off,fs))
def rd(va):
  for v,o,fs in L:
    if v<=va<v+fs: return struct.unpack_from("<Q",d,o+va-v)[0]
for a in sys.argv[2:]:
  va=int(a,16); print(a, hex(rd(va) or 0))
