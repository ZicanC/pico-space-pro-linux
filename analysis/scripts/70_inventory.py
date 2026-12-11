#!/usr/bin/env python3
"""Usage: 70_inventory.py <version_dir> <report_dir> [fs_dir]

Summarise what is inside the extracted filesystems and ramdisks:
partition sizes, firmware blobs, kernel modules, VINTF HALs, init services, APKs.
Only names are recorded, never file contents.
"""
import collections
import os
import re
import sys


def walk(base):
    for dp, dns, fns in os.walk(base):
        for fn in fns:
            p = os.path.join(dp, fn)
            yield p, os.path.relpath(p, base)


def main():
    ver_dir, rep = sys.argv[1], sys.argv[2]
    roots = {}
    fs = sys.argv[3] if len(sys.argv) > 3 else os.path.join(ver_dir, "fs")
    for part in sorted(os.listdir(fs)):
        if os.path.isdir(os.path.join(fs, part)):
            roots[part] = os.path.join(fs, part)
    boot = os.path.join(ver_dir, "boot")
    for dp, dns, _ in os.walk(boot):
        for d in dns:
            if d.endswith(".d"):
                roots[os.path.relpath(os.path.join(dp, d), boot).replace("/", ":")] = os.path.join(dp, d)

    sizes, modules, firmware, apks, services, hals = {}, [], [], [], [], set()
    for part, base in roots.items():
        n = total = 0
        for p, rel in walk(base):
            if os.path.islink(p):
                continue
            n += 1
            total += os.path.getsize(p)
            low = rel.lower()
            if low.endswith(".ko"):
                modules.append((part, rel))
            elif "/firmware/" in "/" + low or low.startswith("firmware/") or low.startswith("image/"):
                firmware.append((part, rel, os.path.getsize(p)))
            elif low.endswith(".apk"):
                apks.append((part, rel))
            if low.endswith(".rc"):
                for line in open(p, errors="replace"):
                    m = re.match(r"\s*service\s+(\S+)\s+(\S+)", line)
                    if m:
                        services.append((part, m.group(1), m.group(2)))
            if "vintf" in low and low.endswith(".xml"):
                t = open(p, errors="replace").read()
                for m in re.finditer(r"<hal[^>]*>\s*<name>([^<]+)</name>", t):
                    hals.add(m.group(1).strip())
        sizes[part] = (n, total)

    def is_pico(s):
        return bool(re.search(r"pico|pvr|swan|bytedance|xr", s, re.I))

    with open(os.path.join(rep, "inventory.md"), "w") as f:
        f.write("# 文件系统清单\n\n由 `analysis/scripts/70_inventory.py` 生成。只记录名称，不含文件内容。\n\n")
        f.write("## 各分区 / ramdisk\n\n| 来源 | 文件数 | 大小 (MiB) |\n|---|---:|---:|\n")
        for part, (n, t) in sorted(sizes.items(), key=lambda kv: -kv[1][1]):
            f.write(f"| `{part}` | {n} | {t / 2**20:.1f} |\n")

        f.write(f"\n## 内核模块（{len(modules)} 个）\n\n")
        by = collections.defaultdict(list)
        for part, rel in modules:
            by[part].append(os.path.basename(rel))
        for part, mods in sorted(by.items()):
            f.write(f"<details><summary><code>{part}</code>：{len(mods)} 个</summary>\n\n")
            f.write(", ".join(f"`{m}`" for m in sorted(set(mods))) + "\n\n</details>\n\n")
        pico_mods = sorted({os.path.basename(r) for _, r in modules if is_pico(r)})
        f.write("名称疑似 PICO / XR 相关的模块：" + (", ".join(f"`{m}`" for m in pico_mods) or "无") + "\n")

        f.write(f"\n## 固件文件（{len(firmware)} 个）\n\n<details><summary>展开</summary>\n\n| 来源 | 路径 | 大小 (KiB) |\n|---|---|---:|\n")
        for part, rel, sz in sorted(firmware):
            f.write(f"| `{part}` | `{rel}` | {sz / 1024:.0f} |\n")
        f.write("\n</details>\n")

        f.write(f"\n## VINTF HAL（{len(hals)} 个）\n\n")
        f.write(", ".join(f"`{h}`" for h in sorted(hals)) + "\n")
        pico_hals = sorted(h for h in hals if is_pico(h))
        f.write("\n疑似 PICO / XR 相关：" + (", ".join(f"`{h}`" for h in pico_hals) or "无") + "\n")

        f.write(f"\n## init 服务（{len(services)} 个）\n\n<details><summary>展开</summary>\n\n| 来源 | 服务 | 可执行文件 |\n|---|---|---|\n")
        for part, name, exe in sorted(services):
            f.write(f"| `{part}` | `{name}` | `{exe}` |\n")
        f.write("\n</details>\n")
        pico_svc = sorted({(n, e) for _, n, e in services if is_pico(n + e)})
        f.write("\n疑似 PICO / XR 相关服务：\n\n" + ("\n".join(f"- `{n}` → `{e}`" for n, e in pico_svc) or "无") + "\n")

        f.write(f"\n## APK（{len(apks)} 个）\n\n<details><summary>展开</summary>\n\n")
        for part, rel in sorted(apks):
            f.write(f"- `{part}/{rel}`\n")
        f.write("\n</details>\n")

    print(f"{len(roots)} roots, {len(modules)} modules, {len(firmware)} firmware, "
          f"{len(hals)} HALs, {len(services)} services, {len(apks)} APKs")
    print("pico modules:", pico_mods[:30])
    print("pico services:", pico_svc[:40])
    print("pico hals:", pico_hals[:30])


if __name__ == "__main__":
    main()
