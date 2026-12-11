#!/usr/bin/env bash
# Usage: 60_device_tree.sh <version>
# Split DTBs from vendor_boot and dtbo, decompile with dtc, and summarise
# model / compatible / Qualcomm board IDs into reports/<version>/dt.md.
source "$(dirname "$0")/common.sh"
psl_version_dirs "$1"
rm -rf "$DT_DIR"; mkdir -p "$DT_DIR/blobs" "$DT_DIR/dts"

python3 - "$DT_DIR/blobs" "$BOOT_DIR"/vendor_boot/dtb "$BOOT_DIR"/boot/dtb "$IMG_DIR"/dtbo.img <<'PY'
import os, struct, sys
out = sys.argv[1]
for src in sys.argv[2:]:
    if not os.path.isfile(src):
        continue
    data = open(src, "rb").read()
    tag = os.path.basename(os.path.dirname(src)) if src.endswith("/dtb") else "dtbo"
    i = n = 0
    while True:
        i = data.find(b"\xd0\x0d\xfe\xed", i)
        if i < 0 or i + 8 > len(data):
            break
        size = struct.unpack(">I", data[i + 4:i + 8])[0]
        if 0x40 < size <= len(data) - i:
            open(os.path.join(out, f"{tag}_{n:03d}.dtb"), "wb").write(data[i:i + size])
            n += 1
            i += size
        else:
            i += 4
    print(f"{src}: {n} blobs")
PY

for b in "$DT_DIR"/blobs/*.dtb; do
  [ -e "$b" ] || continue
  dtc -q -I dtb -O dts -o "$DT_DIR/dts/$(basename "$b" .dtb).dts" "$b" 2>/dev/null || true
done

python3 - "$DT_DIR/dts" "$REPORT_DIR/dt.md" <<'PY'
import os, re, sys, collections
dts_dir, rep = sys.argv[1:3]
rows, compat = [], collections.Counter()
def prop(text, name):
    m = re.search(r"^\t" + re.escape(name) + r"\s*=\s*(.+?);", text, re.M)
    return m.group(1).strip() if m else ""
for fn in sorted(os.listdir(dts_dir)):
    t = open(os.path.join(dts_dir, fn), errors="replace").read()
    rows.append((fn, prop(t, "model"), prop(t, "compatible"), prop(t, "qcom,msm-id"),
                 prop(t, "qcom,board-id"), len(t.splitlines())))
    for c in re.findall(r'compatible\s*=\s*([^;]+);', t):
        for s in re.findall(r'"([^"]+)"', c):
            compat[s] += 1
with open(rep, "w") as f:
    f.write("# 设备树\n\n由 `analysis/scripts/60_device_tree.sh` 生成。DTB 来自 `vendor_boot`、`boot` 和 `dtbo`。\n\n")
    f.write("## 每个 DTB 的根节点\n\n| 文件 | model | compatible | qcom,msm-id | qcom,board-id | 行数 |\n|---|---|---|---|---|---:|\n")
    for r in rows:
        f.write("| " + " | ".join(f"`{x}`" if x != "" else "" for x in r[:5]) + f" | {r[5]} |\n")
    vendors = collections.Counter(s.split(",")[0] for s in compat if "," in s)
    f.write("\n## compatible 厂商前缀统计\n\n| 前缀 | 次数 |\n|---|---:|\n")
    for k, v in vendors.most_common(40):
        f.write(f"| `{k}` | {v} |\n")
    f.write("\n## 全部 compatible（按出现次数）\n\n<details><summary>展开</summary>\n\n| compatible | 次数 |\n|---|---:|\n")
    for k, v in compat.most_common():
        f.write(f"| `{k}` | {v} |\n")
    f.write("\n</details>\n")
for r in rows[:12]:
    print(r[0], "|", r[1], "|", r[2][:90])
print(len(rows), "dts files,", len(compat), "unique compatibles")
PY
