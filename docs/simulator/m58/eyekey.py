#!/usr/bin/env python3
"""Key each eye output of two displaytest evidence records by everything that should decide it
(the AP input sha, the transcript's frame cam / frame mr lines for that eye) and count, per
transcript, the keys present in both runs whose eye output sha differs (M5.8 item 3).

    eyekey.py EVIDENCE_DIR/RUN_A-display EVIDENCE_DIR/RUN_B-display
"""
import collections, glob, os, re, sys


def keys(path):
    out=collections.defaultdict(set); cur_in=None; cam={}; mr={}
    for line in open(path,errors='replace'):
        m=re.search(r'S frame in .*sha=([0-9a-f]+)',line)
        if m: cur_in=m.group(1); continue
        m=re.search(r'S frame cam eye=(\w) (.*)',line)
        if m: cam[m.group(1)]=m.group(2).strip(); continue
        m=re.search(r'S frame mr eye=(\w) (.*)',line)
        if m: mr[m.group(1)]=m.group(2).strip(); continue
        m=re.search(r'S frame out .*kind=eye(\w) .*sha=([0-9a-f]+)',line)
        if m and cur_in and m.group(1) in cam:
            e=m.group(1); out[(cur_in,e,cam[e],mr.get(e))].add(m.group(2))
    return out


da,db=sys.argv[1],sys.argv[2]
tot=collections.Counter()
for fa in sorted(glob.glob(da+'/*transcript-display.txt')):
    fb=os.path.join(db,os.path.basename(fa))
    if not os.path.exists(fb): continue
    a,b=keys(fa),keys(fb); common=set(a)&set(b)
    same=sum(1 for k in common if a[k]==b[k]); diff=[k for k in common if a[k]!=b[k]]
    tot['common']+=len(common); tot['same']+=same; tot['diff']+=len(diff)
    name = os.path.basename(fa).removeprefix('vivian-qemu-frames-').removesuffix('-transcript-display.txt')
    print(name.ljust(22),'eye outputs with identical inputs:',len(common),'same',same,'differ',len(diff))
    for k in diff[:3]: print('   ',k[0],k[1],k[2][:70],sorted(a[k]),sorted(b[k]))
print('TOTAL',dict(tot))
