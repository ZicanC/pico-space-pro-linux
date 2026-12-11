#!/usr/bin/env python3
# 列出两个变体之间“自己的定义文本不同”的类型（symtypes.txt.xz，每行 "类别#名字 定义"；定义里对别的类型只写引用名）。
# 这是 KMI 变化的根源清单：别的符号的 CRC 变化都是因为（直接或间接）引用了这里的某个类型。
# 用法: symtypes-diff.py <基线 out 目录> <变体 out 目录>
import sys, lzma, collections
def types(d):
    r = collections.defaultdict(set)
    for l in lzma.open(d + "/symtypes.txt.xz", "rt"):
        k, _, v = l.rstrip("\n").partition(" ")
        if "#" in k[:2]: r[k].add(v)
    return r
a, b = types(sys.argv[1]), types(sys.argv[2])
unk = lambda vs: {v for v in vs if "UNKNOWN" not in v}
n = 0
for k in sorted(a):
    if k not in b: continue
    da, db = unk(a[k]) , unk(b[k])
    if not da or not db or da == db: continue
    n += 1
    x = sorted(da - db); y = sorted(db - da)
    ta = x[0].split() if x else []; tb = y[0].split() if y else []
    sa, sb = set(ta), set(tb)
    print(f"{k}\n   基线多: {' '.join(t for t in ta if t not in sb)[:300]}\n   变体多: {' '.join(t for t in tb if t not in sa)[:300]}")
print(f"# 定义不同的类型: {n} 个；只在变体里出现的类型: {sum(1 for k in b if k not in a)} 个")
