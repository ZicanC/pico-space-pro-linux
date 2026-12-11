#!/usr/bin/env python3
"""Usage: 55_vivian.py <images_dir> <out_dir> <report_dir>

Analyse the ByteDance "Vivian" co-processor images found in the OTA:
  - PART_INFO container header (kernel, uboot, spl, sbl, scp_fw, c_ddr, lrfpga)
  - U-Boot FIT image inside the `kernel` partition: kernel + device tree
  - built-in initramfs (cpio newc) inside the kernel Image: file list only
Writes <report_dir>/vivian.md and extracts vivian kernel/dtb to <out_dir>.
"""
import os
import re
import struct
import subprocess
import sys

PART_INFO_IMAGES = ["kernel", "uboot", "spl", "sbl", "scp_fw", "c_ddr", "lrfpga"]


def part_info(data):
    if data[:9] != b"PART_INFO":
        return None
    hdr_size, data_off, count, size, kind = struct.unpack("<QQQQQ", data[0x10:0x38])
    key = re.search(rb"prim_[a-z0-9_]+_key_blob", data[:hdr_size])
    return {"header": hdr_size, "data_offset": data_off, "count": count, "size": size,
            "type": kind, "key_blob": key.group().decode() if key else "",
            "first_u32_eq_size": struct.unpack("<I", data[data_off:data_off + 4])[0] == size}


def fdt_nodes(blob):
    """Minimal flattened-device-tree walker -> {path: {prop: bytes}}."""
    magic, total, off_struct, off_strings = struct.unpack(">IIII", blob[:16])
    assert magic == 0xD00DFEED
    strings = blob[off_strings:]
    i, path, nodes = off_struct, [], {}
    while True:
        tok = struct.unpack(">I", blob[i:i + 4])[0]
        i += 4
        if tok == 1:  # BEGIN_NODE
            end = blob.index(b"\0", i)
            path.append(blob[i:end].decode())
            nodes.setdefault("/".join(path) or "/", {})
            i = (end + 4) & ~3
        elif tok == 2:  # END_NODE
            path.pop()
        elif tok == 3:  # PROP
            ln, nameoff = struct.unpack(">II", blob[i:i + 8])
            i += 8
            name = strings[nameoff:strings.index(b"\0", nameoff)].decode()
            nodes["/".join(path) or "/"][name] = blob[i:i + ln]
            i = (i + ln + 3) & ~3
        elif tok == 4:  # NOP
            continue
        elif tok == 9:  # END
            return nodes
        else:
            raise ValueError(f"bad FDT token {tok} at {i}")


def cpio_entries(data, start, end_out=None):
    """Yield (name, mode, size) from a cpio newc archive beginning at start.
    If end_out is a list, the offset just past the trailer is appended to it."""
    i = start
    while data[i:i + 6] in (b"070701", b"070702"):
        try:
            f = [int(data[i + 6 + 8 * k:i + 14 + 8 * k], 16) for k in range(13)]
        except ValueError:
            return
        mode, filesize, namesize = f[1], f[6], f[11]
        name = data[i + 110:i + 110 + namesize - 1].decode(errors="replace")
        i = (i + 110 + namesize + 3) & ~3
        if name == "TRAILER!!!":
            if end_out is not None:
                end_out.append(i)
            return
        yield name, mode, filesize
        i = (i + filesize + 3) & ~3


def main():
    img_dir, out_dir, rep_dir = sys.argv[1:4]
    os.makedirs(out_dir, exist_ok=True)
    lines = ["# Vivian 协处理器", "",
             "由 `analysis/scripts/55_vivian.py` 生成。", "",
             "OTA 里有一组分区不属于高通启动链，而是字节跳动自研芯片 **Vivian** 的固件。"
             "它们都使用自定义的 `PART_INFO` 容器头。", "",
             "## PART_INFO 容器", "",
             "| 分区 | 头大小 | 数据偏移 | 数据大小 | type 字段 | 密钥 blob 名 |",
             "|---|---:|---:|---:|---:|---|"]
    infos = {}
    for p in PART_INFO_IMAGES:
        path = os.path.join(img_dir, p + ".img")
        if not os.path.exists(path):
            continue
        d = open(path, "rb").read()
        pi = part_info(d)
        if pi:
            infos[p] = (pi, d)
            lines.append(f"| `{p}` | {pi['header']:#x} | {pi['data_offset']:#x} | {pi['size']:,} | "
                         f"{pi['type'] if pi['type'] < 1000 else hex(pi['type'])} | `{pi['key_blob']}` |")
    lines += ["", "大多数镜像 type=2，数据区开头 4 字节等于数据大小；`lrfpga` 的头更大（0x230），"
              "格式不同。熵值显示这些数据不是整体加密的（约 6.2–6.9 bit/byte）。", ""]

    # Version / build strings from the boot chain
    lines += ["## 启动链字符串", ""]
    for p in ["spl", "sbl", "uboot"]:
        if p in infos:
            d = infos[p][1]
            hits = sorted({m.group().decode(errors="replace") for m in re.finditer(
                rb"(Bytedance[ -][^\x00\n]{3,60}|jenkins-[^\x00\n]{5,120}|VIVIAN[._][A-Z_.%s]{3,40}|Chip Life Cycle|Anti-rollback)", d)})
            lines.append(f"- `{p}`：" + "；".join(f"`{h}`" for h in hits[:8]))
    lines.append("")

    # FIT image inside `kernel`
    if "kernel" in infos:
        pi, d = infos["kernel"]
        fit_off = d.find(b"\xd0\x0d\xfe\xed", pi["data_offset"])
        total = struct.unpack(">I", d[fit_off + 4:fit_off + 8])[0]
        nodes = fdt_nodes(d[fit_off:fit_off + total])
        root = nodes.get("/", {})
        lines += ["## `kernel` 分区里的 FIT 镜像", "",
                  f"- 偏移：{fit_off:#x}，大小：{total:,} 字节",
                  f"- description：`{root.get('description', b'').rstrip(chr(0).encode()).decode()}`", "",
                  "| 子镜像 | description | type | arch | compression | load | 大小 |",
                  "|---|---|---|---|---|---|---:|"]
        kernel_data = dtb_data = None
        for path, props in nodes.items():
            if path.startswith("/images/") and path.count("/") == 2:
                g = lambda k: props.get(k, b"").rstrip(b"\0").decode(errors="replace")
                load = props.get("load", b"")
                load_s = hex(int.from_bytes(load, "big")) if load else ""
                lines.append(f"| `{path[8:]}` | {g('description')} | {g('type')} | {g('arch')} | "
                             f"{g('compression')} | {load_s} | {len(props.get('data', b'')):,} |")
                if g("type") == "kernel":
                    kernel_data = props["data"]
                elif g("type") == "flat_dt":
                    dtb_data = props["data"]
        lines.append("")
        if dtb_data:
            open(os.path.join(out_dir, "vivian.dtb"), "wb").write(dtb_data)
            dts = os.path.join(out_dir, "vivian.dts")
            subprocess.run(["dtc", "-q", "-I", "dtb", "-O", "dts", "-o", dts,
                            os.path.join(out_dir, "vivian.dtb")], check=False)
            t = open(dts, errors="replace").read() if os.path.exists(dts) else ""
            model = re.search(r'model = "([^"]+)"', t)
            compat = re.search(r'compatible = "([^"]+)"', t)
            cpus = re.findall(r'device_type = "cpu";\s*compatible = "([^"]+)"', t)
            boot = re.search(r'bootargs = "([^"]+)"', t)
            top = re.findall(r"^\t([A-Za-z0-9_,.-]+(?:@[0-9a-f]+)?) \{", t, re.M)
            soc = re.findall(r"^\t\t([A-Za-z0-9_,.-]+(?:@[0-9a-f]+)?) \{",
                             t[t.find("\tsoc {"):t.find("\n\t};", t.find("\tsoc {"))], re.M)
            cams = [n for n in top if n.endswith("-camera")]
            regs = sorted({re.sub(r"-regulator$", "", n) for n in top if n.endswith("-regulator")})
            uniq = lambda xs: sorted({re.sub(r"@.*", "", x) for x in xs})
            lines += ["## Vivian 设备树", "",
                      f"- model：`{model.group(1) if model else ''}`",
                      f"- compatible：`{compat.group(1) if compat else ''}`",
                      f"- CPU：{len(cpus)} × `{cpus[0] if cpus else '?'}`",
                      f"- bootargs：`{boot.group(1) if boot else ''}`",
                      f"- 设备树源码行数：{len(t.splitlines())}", "",
                      f"### 摄像头节点（{len(cams)} 个）", "", ", ".join(f"`{c}`" for c in cams), "",
                      "### 供电域（从 regulator 名推断外设）", "", ", ".join(f"`{r}`" for r in regs), "",
                      "### SoC 外设节点（去掉地址后）", "", ", ".join(f"`{s}`" for s in uniq(soc)), ""]
        if kernel_data:
            open(os.path.join(out_dir, "vivian_Image"), "wb").write(kernel_data)
            ver = re.search(rb"Linux version [^\x00\n]{10,250}", kernel_data)
            lines += ["## Vivian 内核", "",
                      f"- `{ver.group().decode(errors='replace') if ver else '未找到'}`",
                      f"- Image 大小：{len(kernel_data):,} 字节（未压缩，内含 initramfs）", ""]
            # built-in initramfs
            starts, i = [], 0
            while True:
                i = kernel_data.find(b"070701", i)
                if i < 0:
                    break
                end = []
                ents = list(cpio_entries(kernel_data, i, end))
                if len(ents) > 20 and end:
                    starts.append((i, ents))
                    i = end[0]
                else:
                    i += 6
            for off, ents in starts:
                files = [e for e in ents if (e[1] & 0o170000) == 0o100000]
                total_sz = sum(e[2] for e in files)
                tops = {}
                for name, _, sz in files:
                    k = "/".join(name.split("/")[:2]) if name.count("/") else name
                    tops[k] = tops.get(k, 0) + sz
                lines += [f"### initramfs @ {off:#x}", "",
                          f"{len(ents)} 个条目，{len(files)} 个普通文件，合计 {total_sz / 2**20:.1f} MiB。", "",
                          "| 目录 | 大小 (MiB) |", "|---|---:|"]
                for k, v in sorted(tops.items(), key=lambda kv: -kv[1])[:25]:
                    lines.append(f"| `{k}` | {v / 2**20:.1f} |")
                interesting = [n for n, _, _ in files if re.search(
                    r"\.ko$|firmware|davinci|vivian|swan|pico|\.rbf$|\.bit$|init|bin/[^/]+$", n, re.I)]
                lines += ["", "<details><summary>关键文件（内核模块、固件、程序）</summary>", ""]
                lines += [f"- `{n}`" for n in sorted(interesting)[:400]]
                lines += ["", "</details>", ""]
                with open(os.path.join(out_dir, f"initramfs_{off:x}.txt"), "w") as fl:
                    for name, mode, sz in ents:
                        fl.write(f"{mode:06o} {sz:>12} {name}\n")
    open(os.path.join(rep_dir, "vivian.md"), "w").write("\n".join(lines) + "\n")
    print("\n".join(lines[:60]))


if __name__ == "__main__":
    main()
