#!/usr/bin/env python3
"""Usage: 80_copro.py <fs_dir> <vivian_dir> <report_dir> <json_out>

Static, read-only survey of the Qualcomm <-> Vivian "copro" stack:
  - every copro_* / vivid* / lsfpga / hmd_pm / ipclite kernel module:
    .modinfo, exported symbols, imports from sibling modules, device-ish strings
  - Android userspace binaries/libraries that reference copro device nodes
Writes <report_dir>/copro.md and a machine-readable JSON for later steps.
Only names and short identifiers are recorded, never code or data blobs.
"""
import json
import os
import re
import struct
import sys

MOD_RE = re.compile(r"^(copro_.*|vivid.*|lsfpga|hmd_pm|ipclite.*)\.ko$")


class Elf:
    def __init__(self, path):
        self.d = open(path, "rb").read()
        d = self.d
        assert d[:4] == b"\x7fELF" and d[4] == 2, "only ELF64"
        (self.shoff,) = struct.unpack_from("<Q", d, 0x28)
        self.shentsize, self.shnum, self.shstrndx = struct.unpack_from("<HHH", d, 0x3A)
        self.sections = []
        for i in range(self.shnum):
            o = self.shoff + i * self.shentsize
            name, typ, flags, addr, off, size, link, info, align, entsize = struct.unpack_from(
                "<IIQQQQIIQQ", d, o)
            self.sections.append(dict(name=name, type=typ, off=off, size=size, link=link, entsize=entsize))
        strtab = self.sections[self.shstrndx]
        for s in self.sections:
            s["name"] = self._cstr(strtab["off"] + s["name"])

    def _cstr(self, o):
        return self.d[o:self.d.index(b"\0", o)].decode(errors="replace")

    def section(self, name):
        for s in self.sections:
            if s["name"] == name:
                return self.d[s["off"]:s["off"] + s["size"]]
        return b""

    def symbols(self):
        """Yield (name, defined, bind, type) from .symtab or .dynsym."""
        for s in self.sections:
            if s["type"] not in (2, 11):  # SHT_SYMTAB, SHT_DYNSYM
                continue
            strs = self.sections[s["link"]]
            for i in range(s["size"] // 24):
                o = s["off"] + i * 24
                nm, info, other, shndx, value, size = struct.unpack_from("<IBBHQQ", self.d, o)
                if nm == 0:
                    continue
                yield self._cstr(strs["off"] + nm), shndx != 0, info >> 4, info & 0xF

    def strings(self, minlen=4):
        out = []
        for s in self.sections:
            if s["name"].startswith((".rodata", ".modinfo", "__ksymtab_strings")) or s["name"] == ".data":
                for m in re.finditer(rb"[\x20-\x7e]{%d,}" % minlen, self.d[s["off"]:s["off"] + s["size"]]):
                    out.append(m.group().decode())
        return out


def modinfo(e):
    info = {}
    for kv in e.section(".modinfo").split(b"\0"):
        if b"=" in kv:
            k, v = kv.decode(errors="replace").split("=", 1)
            info.setdefault(k, []).append(v)
    return info


def survey_module(path):
    e = Elf(path)
    mi = modinfo(e)
    exported = sorted({n[len("__ksymtab_"):] for n, d, b, t in e.symbols() if n.startswith("__ksymtab_")})
    if not exported:
        exported = sorted(set(e.section("__ksymtab_strings").decode(errors="replace").split("\0")) - {""})
    undefined = sorted({n for n, d, b, t in e.symbols() if not d and b == 1})
    funcs = sorted({n for n, d, b, t in e.symbols() if d and t == 2})
    strs = e.strings()
    dev = sorted({s for s in strs if re.fullmatch(r"(/dev/)?[a-z][a-z0-9_\-]{2,40}", s)
                  and re.search(r"copro|vivid|vivian|lite|rpc|ipc|mesh|hdma|pcie|vtty|rmtfs|nv|sensor|als|pm|boot|fw|fpga|hmd|ramdump|diag|queue|virtio", s)})
    ioctls = sorted({s for s in strs if re.search(r"ioctl|IOCTL|_IOC|cmd", s)})[:40]
    fmt = [s for s in strs if "%" in s or re.search(r"copro|vivian|vivid|pcie|bar|doorbell|msi|channel|ring|queue|boot|firmware|mailbox", s, re.I)]
    of = sorted({s for s in strs if re.fullmatch(r"[a-z0-9\-]+,[a-z0-9_\-]+", s)})
    fw = sorted({s for s in strs if re.search(r"\.(bin|img|mbn|elf|fw)$|/firmware|by-name|/vendor/|/data/", s)})
    return {
        "path": path, "modinfo": mi, "exported": exported, "undefined": undefined,
        "functions": funcs, "device_strings": dev, "ioctl_strings": ioctls,
        "of_compatible": of, "file_paths": fw, "messages": fmt[:300],
    }


def survey_userspace(fs_dir, needles):
    hits = []
    pat = re.compile(rb"(/dev/[a-zA-Z0-9_\-/]*(" + b"|".join(needles) + rb")[a-zA-Z0-9_\-]*)")
    for sub in ("vendor/bin", "vendor/lib64", "system_ext/bin", "system_ext/lib64", "vendor/bin/hw",
                "system/system/bin", "system/system/lib64", "odm/bin", "odm/lib64"):
        base = os.path.join(fs_dir, sub)
        if not os.path.isdir(base):
            continue
        for fn in sorted(os.listdir(base)):
            p = os.path.join(base, fn)
            if not os.path.isfile(p) or os.path.islink(p) or os.path.getsize(p) > 64 << 20:
                continue
            d = open(p, "rb").read()
            nodes = sorted({m.group(1).decode(errors="replace") for m in pat.finditer(d)})
            if nodes:
                hits.append({"file": f"{sub}/{fn}", "nodes": nodes})
    return hits


def main():
    fs_dir, viv_dir, rep_dir, json_out = sys.argv[1:5]
    mod_dir = os.path.join(fs_dir, "vendor_dlkm/lib/modules")
    mods = {}
    for fn in sorted(os.listdir(mod_dir)):
        if MOD_RE.match(fn):
            mods[fn[:-3]] = survey_module(os.path.join(mod_dir, fn))

    # which sibling provides each imported symbol
    provider = {s: m for m, r in mods.items() for s in r["exported"]}
    for m, r in mods.items():
        r["imports_from"] = {}
        for s in r["undefined"]:
            if s in provider and provider[s] != m:
                r["imports_from"].setdefault(provider[s], []).append(s)

    needles = [b"copro", b"vivid", b"vivian", b"literpc", b"liteipc", b"litequeue", b"lite_",
               b"mesh", b"cnv", b"rmtfs", b"hdma", b"vtty", b"lsfpga", b"hmd"]
    users = survey_userspace(fs_dir, needles)

    for r in mods.values():
        r["modinfo"].pop("author", None)
    json.dump({"modules": mods, "userspace": users}, open(json_out, "w"), indent=1, ensure_ascii=False)

    L = ["# copro 协议栈：静态清单", "",
         "由 `analysis/scripts/80_copro.py` 生成。只读取符号名、模块元信息和短字符串。", "",
         "## 模块总览", "",
         "| 模块 | 描述 | 许可证 | 依赖（modinfo） | 导出符号数 | 函数数 |",
         "|---|---|---|---|---:|---:|"]
    for m, r in mods.items():
        mi = r["modinfo"]
        L.append(f"| `{m}` | {'; '.join(mi.get('description', ['']))} | {', '.join(mi.get('license', ['']))} | "
                 f"{', '.join(f'`{x}`' for x in ','.join(mi.get('depends', [''])).split(',') if x)} | "
                 f"{len(r['exported'])} | {len(r['functions'])} |")

    L += ["", "## 模块之间的依赖（按实际导入的符号）", "", "```"]
    for m, r in mods.items():
        for dep, syms in sorted(r["imports_from"].items()):
            L.append(f"{m} -> {dep}  ({len(syms)}: {', '.join(syms[:6])}{' …' if len(syms) > 6 else ''})")
    L += ["```", ""]

    L += ["## 每个模块的细节", ""]
    for m, r in mods.items():
        mi = r["modinfo"]
        L += [f"### `{m}`", ""]
        for k in ("description", "alias", "parm", "softdep", "import_ns"):  # no "author": personal data
            if k in mi:
                L.append(f"- **{k}**：" + "；".join(f"`{v}`" for v in mi[k][:12]))
        if r["of_compatible"]:
            L.append("- **of compatible**：" + ", ".join(f"`{c}`" for c in r["of_compatible"]))
        if r["exported"]:
            L.append(f"- **导出符号（{len(r['exported'])}）**：" + ", ".join(f"`{s}`" for s in r["exported"][:60]))
        if r["device_strings"]:
            L.append("- **设备 / 通道名候选**：" + ", ".join(f"`{s}`" for s in r["device_strings"][:40]))
        if r["file_paths"]:
            L.append("- **文件路径**：" + ", ".join(f"`{s}`" for s in r["file_paths"][:20]))
        L.append("")

    L += ["## Android 用户空间里引用的设备节点", "", "| 文件 | 设备节点 |", "|---|---|"]
    for u in users:
        L.append(f"| `{u['file']}` | " + ", ".join(f"`{n}`" for n in u["nodes"][:12]) + " |")
    open(os.path.join(rep_dir, "copro.md"), "w").write("\n".join(L) + "\n")

    for m, r in mods.items():
        print(f"{m:<18} exp={len(r['exported']):<4} fn={len(r['functions']):<4} desc={r['modinfo'].get('description', [''])[0][:60]}")
    print(len(users), "userspace files reference copro-ish device nodes")


if __name__ == "__main__":
    main()
