#!/usr/bin/env python3
"""Usage: 20_identify_images.py <images_dir> <report_dir>

Identify each partition image by magic bytes, compute SHA-256, and write:
  <report_dir>/images.md        human-readable inventory
  <report_dir>/images.sha256    checksums (hashes only)
"""
import hashlib
import os
import struct
import subprocess
import sys

MAGICS = [
    (0, b"ANDROID!", "android-boot"),
    (0, b"VNDRBOOT", "vendor-boot"),
    (0, b"AVB0", "avb-vbmeta"),
    (0, b"\x7fELF", "elf"),
    (0, b"\xd0\x0d\xfe\xed", "dtb"),
    (0, b"\xd7\xb7\xab\x1e", "dtbo-table"),
    (0, b"\x3a\xff\x26\xed", "android-sparse"),
    (0, b"MZ", "pe/efi"),
    (0, b"\x1f\x8b", "gzip"),
    (0, b"\xfd7zXZ", "xz"),
    (0, b"\x04\x22\x4d\x18", "lz4"),
    (0, b"\x02\x21\x4c\x18", "lz4-legacy"),
    (0, b"BZh", "bzip2"),
    (0, b"\x28\xb5\x2f\xfd", "zstd"),
    (0, b"UBI#", "ubi"),
    (0, b"\x27\x05\x19\x56", "u-boot-legacy"),
    (1024, b"\xe2\xe1\xf5\xe0", "erofs"),
    (1080, b"\x53\xef", "ext4"),
]


def identify(path):
    with open(path, "rb") as f:
        head = f.read(4096)
    for off, magic, name in MAGICS:
        if head[off:off + len(magic)] == magic:
            if name == "elf" and len(head) > 18:
                machine = struct.unpack("<H", head[18:20])[0]
                name += {0xB7: " (aarch64)", 0x28: " (arm32)", 0xA4: " (hexagon)",
                         0xF3: " (riscv)"}.get(machine, f" (machine 0x{machine:x})")
            return name
    if not head.strip(b"\x00"):
        return "zero-filled-head"
    try:
        return "unknown: " + subprocess.run(["file", "-b", path], capture_output=True,
                                            text=True).stdout.strip()[:60]
    except OSError:
        return "unknown"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    img_dir, report_dir = sys.argv[1], sys.argv[2]
    os.makedirs(report_dir, exist_ok=True)
    rows = []
    for name in sorted(os.listdir(img_dir)):
        if not name.endswith(".img"):
            continue
        p = os.path.join(img_dir, name)
        rows.append((name[:-4], os.path.getsize(p), identify(p), sha256(p)))
    rows.sort(key=lambda r: -r[1])

    with open(os.path.join(report_dir, "images.sha256"), "w") as f:
        for name, _, _, digest in sorted(rows):
            f.write(f"{digest}  {name}.img\n")

    with open(os.path.join(report_dir, "images.md"), "w") as f:
        f.write("# 分区镜像清单\n\n由 `analysis/scripts/20_identify_images.py` 生成。类型按文件头魔数判断。\n\n")
        f.write("| 分区 | 大小 (MiB) | 类型 | SHA-256（前 16 位） |\n|---|---:|---|---|\n")
        for name, size, kind, digest in rows:
            f.write(f"| `{name}` | {size / 2**20:.1f} | {kind} | `{digest[:16]}` |\n")
        kinds = {}
        for _, _, kind, _ in rows:
            kinds[kind.split(" ")[0]] = kinds.get(kind.split(" ")[0], 0) + 1
        f.write("\n## 按类型统计\n\n| 类型 | 数量 |\n|---|---:|\n")
        for k, v in sorted(kinds.items(), key=lambda kv: -kv[1]):
            f.write(f"| {k} | {v} |\n")
    for r in rows:
        print(f"{r[0]:<22}{r[1] / 2**20:>10.1f} MiB  {r[2]}")


if __name__ == "__main__":
    main()
