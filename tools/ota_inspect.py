#!/usr/bin/env python3
"""Read-only inspector for Android A/B OTA packages (zip) or bare payload.bin.

Prints OTA metadata and the partition list from the payload manifest without
extracting anything. Only reads the first few hundred KB of the payload.

Usage:
  python3 tools/ota_inspect.py <ota.zip | payload.bin>              # human-readable
  python3 tools/ota_inspect.py <file> --markdown                     # Markdown table
  python3 tools/ota_inspect.py <file> --json                         # JSON
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
import zipfile
from typing import Iterator, Tuple

OP_TYPES = {
    0: "REPLACE", 1: "REPLACE_BZ", 2: "MOVE", 3: "BSDIFF", 4: "SOURCE_COPY",
    5: "SOURCE_BSDIFF", 6: "ZERO", 7: "DISCARD", 8: "REPLACE_XZ", 9: "PUFFDIFF",
    10: "BROTLI_BSDIFF", 11: "ZUCCHINI", 12: "LZ4DIFF_BSDIFF",
    13: "LZ4DIFF_PUFFDIFF", 14: "REPLACE_ZSTD",
}


def _varint(b: bytes, i: int) -> Tuple[int, int]:
    result = shift = 0
    while True:
        c = b[i]
        i += 1
        result |= (c & 0x7F) << shift
        shift += 7
        if c < 0x80:
            return result, i


def _fields(b: bytes) -> Iterator[Tuple[int, int, object]]:
    """Minimal protobuf wire-format reader."""
    i = 0
    while i < len(b):
        key, i = _varint(b, i)
        num, wt = key >> 3, key & 7
        if wt == 0:
            val, i = _varint(b, i)
        elif wt == 2:
            ln, i = _varint(b, i)
            val = b[i:i + ln]
            i += ln
        elif wt == 1:
            val = b[i:i + 8]
            i += 8
        elif wt == 5:
            val = b[i:i + 4]
            i += 4
        else:
            raise ValueError(f"unsupported wire type {wt}")
        yield num, wt, val


def locate_payload(path: str) -> Tuple[int, dict]:
    """Return (payload offset in file, ota metadata dict)."""
    meta: dict = {}
    with open(path, "rb") as f:
        if f.read(4) == b"CrAU":
            return 0, meta
    with zipfile.ZipFile(path) as z:
        if "META-INF/com/android/metadata" in z.namelist():
            for line in z.read("META-INF/com/android/metadata").decode().splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    meta[k.strip()] = v.strip()
        info = z.getinfo("payload.bin")
        if info.compress_type != zipfile.ZIP_STORED:
            raise SystemExit("payload.bin is compressed inside the zip; extract it first")
    with open(path, "rb") as f:
        f.seek(info.header_offset)
        hdr = f.read(30)
        name_len, extra_len = struct.unpack("<HH", hdr[26:30])
        return info.header_offset + 30 + name_len + extra_len, meta


def read_manifest(path: str, offset: int) -> dict:
    with open(path, "rb") as f:
        f.seek(offset)
        magic, version, manifest_size = struct.unpack(">4sQQ", f.read(20))
        if magic != b"CrAU":
            raise SystemExit("not an update_engine payload (missing CrAU magic)")
        if version >= 2:
            f.read(4)  # metadata signature size
        manifest = f.read(manifest_size)

    out = {"payload_version": version, "manifest_size": manifest_size,
           "minor_version": None, "partial_update": False, "partitions": []}
    for num, _, val in _fields(manifest):
        if num == 12:
            out["minor_version"] = val
        elif num == 16:
            out["partial_update"] = bool(val)
        elif num == 13:
            part = {"name": None, "size": 0, "has_old_info": False, "ops": {}}
            for n2, _, v2 in _fields(val):
                if n2 == 1:
                    part["name"] = v2.decode()
                elif n2 == 6:
                    part["has_old_info"] = True
                elif n2 == 7:
                    for n3, _, v3 in _fields(v2):
                        if n3 == 1:
                            part["size"] = v3
                elif n2 == 8:
                    for n3, _, v3 in _fields(v2):
                        if n3 == 1:
                            t = OP_TYPES.get(v3, str(v3))
                            part["ops"][t] = part["ops"].get(t, 0) + 1
            out["partitions"].append(part)
    out["partitions"].sort(key=lambda p: -p["size"])
    out["is_full_payload"] = out["minor_version"] == 0 and not any(
        p["has_old_info"] for p in out["partitions"])
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("file")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--json", action="store_true")
    g.add_argument("--markdown", action="store_true")
    args = ap.parse_args()

    offset, meta = locate_payload(args.file)
    info = read_manifest(args.file, offset)
    info["ota_metadata"] = meta
    total = sum(p["size"] for p in info["partitions"])

    if args.json:
        print(json.dumps(info, indent=2, ensure_ascii=False))
        return 0

    if args.markdown:
        print("| # | 分区 | 大小 (MiB) | 差分 | 操作类型 |")
        print("|---|---|---:|---|---|")
        for i, p in enumerate(info["partitions"], 1):
            print(f"| {i} | `{p['name']}` | {p['size'] / 2**20:.1f} | "
                  f"{'是' if p['has_old_info'] else '否'} | {', '.join(p['ops'])} |")
        print(f"\n共 {len(info['partitions'])} 个分区，解压后合计 {total / 2**30:.2f} GiB。")
        return 0

    for k, v in meta.items():
        print(f"{k:<32}{v}")
    print(f"\npayload version {info['payload_version']}, minor_version "
          f"{info['minor_version']} -> {'FULL' if info['is_full_payload'] else 'INCREMENTAL'}")
    print(f"{len(info['partitions'])} partitions, {total / 2**30:.2f} GiB uncompressed\n")
    for p in info["partitions"]:
        print(f"{p['name']:<24}{p['size'] / 2**20:>12.1f} MiB  {','.join(p['ops'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
