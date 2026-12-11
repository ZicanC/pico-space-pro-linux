#!/usr/bin/env python3
# 比较两个变体的 KMI：genksyms 的“自然”CRC（natural-crcs.tsv，没被原厂值覆盖之前的）逐个符号比较。
# genksyms 的 CRC 是导出符号的原型连同它用到的全部类型定义的哈希：任何一个被引用到的结构体变了，CRC 就变。
# 用法: kmi-compare.py <基线 out 目录> <变体 out 目录> [--imports stock-module-imports.tsv]
# 输出：符号总数、CRC 变了的、只在一边有的；给了 --imports 时，再统计原厂模块导入了多少个受影响的符号、涉及多少个模块。
import sys, lzma, collections
def crcs(d):
    r = {}
    for l in open(d + "/natural-crcs.tsv"):
        c, n = l.rstrip("\n").split("\t")
        r[n] = c
    return r
a, b = crcs(sys.argv[1]), crcs(sys.argv[2])
changed = sorted(n for n in a if n in b and a[n] != b[n])
only_a = sorted(n for n in a if n not in b); only_b = sorted(n for n in b if n not in a)
print(f"基线 {sys.argv[1]}: {len(a)} 个导出符号；变体 {sys.argv[2]}: {len(b)} 个")
print(f"CRC 不同: {len(changed)}；只在基线: {len(only_a)}；只在变体（新增导出）: {len(only_b)}")
if "--imports" in sys.argv:
    f = sys.argv[sys.argv.index("--imports") + 1]
    mods = collections.defaultdict(set); allmods = set()
    cs = set(changed) | set(only_a)
    for l in open(f):
        if l.startswith("#"): continue
        loc, mod, sym = l.split("\t")[:3]
        allmods.add(mod)
        if sym in cs: mods[mod].add(sym)
    used = set().union(*mods.values()) if mods else set()
    print(f"原厂模块导入的符号里受影响的: {len(used)} 个；受影响的原厂模块: {len(mods)} / {len(allmods)}")
    for m in sorted(mods, key=lambda m: -len(mods[m]))[:15]:
        print(f"  {m}: {len(mods[m])} 个符号，例如 {', '.join(sorted(mods[m])[:4])}")
# 哪些类型定义变了（symtypes.txt.xz：每行 "类别#名字 定义"）
def types(d):
    r = collections.defaultdict(set)
    try:
        for l in lzma.open(d + "/symtypes.txt.xz", "rt"):
            k, _, v = l.rstrip("\n").partition(" ")
            if k[:2] in ("s#", "u#", "e#", "t#"): r[k].add(v)
    except FileNotFoundError:
        pass
    return r
ta, tb = types(sys.argv[1]), types(sys.argv[2])
if ta and tb:
    ch = sorted(k for k in ta if k in tb and ta[k] != tb[k] and not all(v.endswith("{ UNKNOWN }") or "UNKNOWN" in v for v in ta[k] ^ tb[k]))
    # 只列“自己的成员变了”的类型：定义文本里除了对别的类型的引用（s#x、t#x…）之外有差别
    print(f"定义不同的类型（struct/union/enum/typedef）: {len(ch)} 个")
    for k in ch[:60]:
        da = sorted(ta[k] - tb[k]); db = sorted(tb[k] - ta[k])
        la = set(da[0].split()) if da else set(); lb = set(db[0].split()) if db else set()
        print(f"  {k}: 基线多 [{' '.join(sorted(la - lb))[:160]}] 变体多 [{' '.join(sorted(lb - la))[:160]}]")
for n in changed[:40]: print("  changed", n)
if len(changed) > 40: print(f"  … 共 {len(changed)} 个")
for n in only_a[:20]: print("  only-baseline", n)
sys.exit(0)
