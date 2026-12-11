#!/usr/bin/env python3
"""Usage: 40_collect_props.py <fs_dir> <boot_dir> <report_dir>

Collect Android system properties from every *.prop file and write props.md.
Device-unique values (serials etc.) are not present in build.prop files.
"""
import os
import re
import sys

KEY_PATTERNS = [
    r"^ro\.product\.(.*\.)?(device|name|model|brand|manufacturer|board)$",
    r"^ro\.board\.", r"^ro\.soc\.", r"^ro\.hardware", r"^ro\.boot\.(hardware|product)",
    r"^ro\.build\.(fingerprint|version\.(release|sdk|security_patch|incremental)|display\.id|type|tags)$",
    r"^ro\.vendor\.build\.(fingerprint|security_patch)$", r"^ro\.product\.first_api_level$",
    r"^ro\.vendor\.api_level$", r"^ro\.board\.(first_)?api_level$",
    r"^ro\.(pico|pvr|pui|swan)\.", r"^persist\.(pico|pvr)\.", r"^ro\.kernel\.",
    r"^ro\.opengles\.version$", r"^ro\.hardware\.(egl|vulkan|gralloc|hwcomposer)",
    r"^ro\.crypto\.", r"^ro\.boot\.(dynamic_partitions|virtual_ab)", r"^ro\.virtual_ab\.",
    r"^ro\.zygote$", r"^ro\.surface_flinger\.",
]
KEY_RE = [re.compile(p) for p in KEY_PATTERNS]


def parse(path):
    out = {}
    try:
        for line in open(path, errors="replace"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def main():
    fs_dir, boot_dir, report_dir = sys.argv[1:4]
    files = []
    for root_dir in (fs_dir, boot_dir):
        for dp, _, fns in os.walk(root_dir):
            for fn in fns:
                if fn.endswith(".prop") or fn in ("prop.default",):
                    p = os.path.join(dp, fn)
                    if os.path.isfile(p) and not os.path.islink(p):
                        files.append(p)
    files.sort()
    merged = {}
    with open(os.path.join(report_dir, "props.md"), "w") as f:
        f.write("# 系统属性\n\n由 `analysis/scripts/40_collect_props.py` 生成，只摘录与硬件和构建相关的属性。\n\n")
        f.write("## 属性文件\n\n| 文件 | 属性数 |\n|---|---:|\n")
        per_file = []
        for p in files:
            props = parse(p)
            rel = os.path.relpath(p, os.path.dirname(fs_dir))
            per_file.append((rel, props))
            f.write(f"| `{rel}` | {len(props)} |\n")
        f.write("\n## 关键属性\n\n| 属性 | 值 | 来源 |\n|---|---|---|\n")
        for rel, props in per_file:
            for k, v in sorted(props.items()):
                if any(r.search(k) for r in KEY_RE):
                    merged.setdefault(k, []).append((v, rel))
        for k in sorted(merged):
            for v, rel in merged[k]:
                f.write(f"| `{k}` | `{v}` | {rel} |\n")
    for k in sorted(merged):
        if re.search(r"platform|soc|hardware$|product\.(vendor\.)?(device|name|board)$|board\.", k):
            print(k, "=", sorted({v for v, _ in merged[k]}))


if __name__ == "__main__":
    main()
