#!/usr/bin/env python3
"""needed-closure：对扫描结果里没加载成功的库，算 DT_NEEDED 闭包，看它是否依赖某个库（默认 libcrypto.so）。
用法：needed-closure.py <scan.tsv> <原厂 fs 根> <apex 根> [库名]   输出：类别 库 结果 是否依赖"""
import os, subprocess, sys
tsv, fs, apex = sys.argv[1:4]
target = sys.argv[4] if len(sys.argv) > 4 else "libcrypto.so"
DIRS = [f"{fs}/vendor/lib64", f"{fs}/vendor/lib64/hw", f"{fs}/vendor/lib64/egl", f"{fs}/odm/lib64",
        f"{fs}/system/system/lib64", f"{fs}/system_ext/lib64", f"{apex}/com.android.runtime/lib64/bionic"]
cache = {}
def needed(path):
    if path not in cache:
        try:
            out = subprocess.run(["readelf", "-d", path], capture_output=True, text=True).stdout
        except OSError:
            out = ""
        cache[path] = [l.split("[")[1].split("]")[0] for l in out.splitlines() if "(NEEDED)" in l]
    return cache[path]
def find(name):
    for d in DIRS:
        p = os.path.join(d, name)
        if os.path.exists(p):
            return p
def closure(path):
    seen, todo = set(), [path]
    while todo:
        p = todo.pop()
        for n in needed(p):
            if n not in seen:
                seen.add(n)
                q = find(n)
                if q: todo.append(q)
    return seen
stats = {}
for line in open(tsv):
    c, lib, res, *_ = line.rstrip("\n").split("\t")
    real = lib.replace("/vendor/", f"{fs}/vendor/", 1).replace("/system/", f"{fs}/system/system/", 1).replace("/odm/", f"{fs}/odm/", 1)
    dep = target in closure(real)
    k = (c, res, dep); stats[k] = stats.get(k, 0) + 1
    if res not in ("OK",):
        print(f"{c}\t{lib}\t{res}\t{'依赖 ' + target if dep else '不依赖 ' + target}")
print("# 汇总（类别 结果 依赖" + target + " 数量）")
for (c, res, dep), n in sorted(stats.items()):
    print(f"# {c}\t{res}\t{'是' if dep else '否'}\t{n}")
