#!/usr/bin/env python3
# 用法: layout-check.py <nm -S 的输出> <pahole -s 原厂BTF 的输出> [--strict]
# 逐个比较布局探针里结构体的大小与原厂内核 BTF 记录的大小，输出 "名字 我们 原厂 SAME|DIFF|原厂BTF里没有"。
# --strict：有 DIFF 就返回 1（baseline 和 psl 变体必须全部 SAME）。
import sys
ours = {}
for l in open(sys.argv[1]):
    p = l.split()
    if len(p) == 4 and p[3].startswith("psl_sz__"):
        ours[p[3][8:]] = int(p[1], 16)
stock = {}
for l in open(sys.argv[2]):
    p = l.split()
    if len(p) >= 2 and p[1].isdigit():
        stock.setdefault(p[0], int(p[1]))
diff = 0
for n in sorted(ours):
    s = stock.get(n)
    st = "原厂BTF里没有" if s is None else ("SAME" if s == ours[n] else "DIFF")
    diff += st == "DIFF"
    print(f"{n}\t{ours[n]}\t{s if s is not None else '-'}\t{st}")
print(f"# {len(ours)} 个结构体，{sum(1 for n in ours if stock.get(n) == ours[n])} 个与原厂大小相同，{diff} 个不同")
sys.exit(1 if diff and "--strict" in sys.argv else 0)
