import sys,re
def load(p):
    d={}
    for l in open(p):
        l=l.rstrip('\n')
        m=re.match(r'^CONFIG_([A-Za-z0-9_]+)=(.*)$',l)
        if m: d[m.group(1)]=m.group(2); continue
        m=re.match(r'^# CONFIG_([A-Za-z0-9_]+) is not set$',l)
        if m: d[m.group(1)]='n'
    return d
a=load(sys.argv[1]); b=load(sys.argv[2])
for k in sorted(set(a)|set(b)):
    va=a.get(k); vb=b.get(k)
    if va==vb: continue
    if vb is None: print('-%s %s'%(k,va))
    elif va is None: print('+%s %s'%(k,vb))
    else: print(' %s %s -> %s'%(k,va,vb))
