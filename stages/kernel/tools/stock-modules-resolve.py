#!/usr/bin/env python3
# 原厂模块在自编内核上“装不装得上”的静态判断（不加载任何东西）。
# 用法: stock-modules-resolve.py <变体 out 目录> <Stage B 的 out/modbuild 目录>
# 规则：原厂模块的每个导入符号必须由 (a) 自编 vmlinux，或 (b) 自编的树内模块，或 (c) 另一个装得上的原厂模块导出；
#       CRC 必须相同（自编内核给原厂有的符号写的是原厂 CRC，这里照样核对一遍）。
# 输出：原厂 Image 导出而自编内核没有的符号（按需要它的模块数排序）、装不上的模块及原因、各分区的统计。
import sys, collections
out, abi = sys.argv[1], sys.argv[2]
ours = {}          # 符号 -> (crc, 提供者)
for l in open(out + "/Module.symvers"):
    p = l.rstrip("\n").split("\t")
    ours[p[1]] = (int(p[0], 16), p[2])
stock_img = {}
for l in open(abi + "/stock-exports.tsv"):
    if l.startswith("#"): continue
    p = l.split("\t"); stock_img[p[0]] = int(p[1], 16)
mod_exports = collections.defaultdict(dict)      # 原厂模块 -> {符号: crc}
for l in open(abi + "/stock-module-exports.tsv"):
    if l.startswith("#"): continue
    p = l.split("\t"); mod_exports[p[4]][p[0]] = int(p[1], 16)
loc = {}; signed = {}
for l in open(abi + "/stock-modules.tsv"):
    if l.startswith("#"): continue
    p = l.split("\t"); loc.setdefault(p[2], set()).add(p[0]); signed[p[2]] = p[3] == "1"
imports = collections.defaultdict(dict)          # 模块 -> {符号: crc}
for l in open(abi + "/stock-module-imports.tsv"):
    if l.startswith("#"): continue
    p = l.rstrip("\n").split("\t"); imports[p[1]][p[2]] = (int(p[3], 16) if p[3].startswith("0x") else None, p[4])
missing_img = sorted(s for s in stock_img if s not in ours or not ours[s][1].startswith("vmlinux") and "/" not in ours[s][1] and False)
missing_img = sorted(s for s in stock_img if s not in ours)
crc_bad = sorted(s for s in stock_img if s in ours and ours[s][0] != stock_img[s])
print(f"原厂 Image 导出 {len(stock_img)} 个符号；自编内核（vmlinux + 树内模块）导出 {len(ours)} 个")
print(f"原厂 Image 有、自编内核没有的导出: {len(missing_img)} 个；都有但 CRC 不同: {len(crc_bad)} 个")
need = collections.defaultdict(set)
for m, im in imports.items():
    for s in im:
        if s in missing_img: need[s].add(m)
# 逐轮淘汰：导入解析不了的模块装不上，它导出的符号也就没了
bad = {}
while True:
    progress = False
    for m, im in imports.items():
        if m in bad: continue
        why = []
        for s, (crc, prov) in im.items():
            if s in ours:
                if crc is not None and ours[s][0] != crc: why.append(f"{s}（CRC 不同）")
                continue
            provs = [pm for pm in mod_exports if s in mod_exports[pm]]
            if not provs: why.append(f"{s}（自编内核没有导出）")
            elif all(pm in bad for pm in provs): why.append(f"{s}（由装不上的 {provs[0]} 提供）")
        if why: bad[m] = why; progress = True
    if not progress: break
allmods = set(imports) | set(loc)
print(f"原厂模块 {len(allmods)} 个（按名字去重）：静态上装得上 {len(allmods) - len(bad)} 个，装不上 {len(bad)} 个")
for part in ("vendor_boot", "system_dlkm", "vendor_dlkm"):
    ms = [m for m in allmods if part in loc.get(m, ())]
    print(f"  {part}: {len(ms)} 个，装不上 {sum(1 for m in ms if m in bad)} 个")
direct = {m: w for m, w in bad.items() if any("自编内核没有导出" in x or "CRC 不同" in x for x in w)}
print(f"其中直接缺符号的 {len(direct)} 个，其余 {len(bad) - len(direct)} 个是因为依赖的模块装不上")
print("\n== 自编内核缺的符号（原厂 Image 导出、原厂模块在用），按需要它的模块数排序")
for s in sorted(need, key=lambda s: (-len(need[s]), s)):
    print(f"  {s}\t{len(need[s])} 个模块: {' '.join(sorted(need[s])[:6])}{' …' if len(need[s]) > 6 else ''}")
print(f"\n== 原厂 Image 导出、自编内核没有、但没有任何原厂模块用到的: {len([s for s in missing_img if s not in need])} 个")
print("\n== 直接缺符号的模块")
for m in sorted(direct): print(f"  {m}\t{'; '.join(direct[m][:5])}{' …' if len(direct[m]) > 5 else ''}")
print("\n== 因依赖而装不上的模块")
for m in sorted(set(bad) - set(direct)): print(f"  {m}\t{bad[m][0]}")
