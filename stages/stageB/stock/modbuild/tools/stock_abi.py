#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Recover the module ABI of a stock GKI kernel from its binaries only.

Inputs (read-only, referenced by path):
  --image   uncompressed arm64 Image (flat binary, CONFIG_RELOCATABLE, PREL32 ksymtab)
  --moddir  LABEL=DIR, repeatable: directories that contain stock *.ko files

Outputs (all in --out):
  stock-exports.tsv            export table of the Image: name, crc, gpl-only, namespace, ...
  stock-module-exports.tsv     symbols exported by the stock modules
  stock-module-imports.tsv     every (module, symbol, crc) import and how it resolves
  stock-modules.tsv            per-module summary (vermagic, signature, struct module size, ...)
  stock-permitted-imports.txt  permitted_symbol_imports[] of the Image (what unsigned modules may import)
  stock-protected-exports.txt  protected_symbol_exports[] of the Image (what unsigned modules must not export)
  stock-vmlinux.btf            raw BTF blob of the Image (for pahole)
  Module.symvers               synthesised: Image exports + exports of all stock modules
  stock-abi-report.txt         cross-checks

No third-party modules are needed.
"""
import argparse
import array
import collections
import os
import struct
import sys

IDSTART = frozenset(b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_")
IDCHARS = frozenset(b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_0123456789.$")
MODULE_SIG_STRING = b"~Module signature appended~\n"


def die(msg):
    sys.stderr.write("stock_abi: error: %s\n" % msg)
    sys.exit(1)


# --------------------------------------------------------------------------- Image

class Image:
    def __init__(self, path):
        self.path = path
        self.d = open(path, "rb").read()
        d = self.d
        if d[0x38:0x3c] != b"ARMd":
            die("%s: not an arm64 Image (magic)" % path)
        self.text_offset, self.image_size, self.flags = struct.unpack_from("<QQQ", d, 8)
        self.size = len(d)

    def cstr(self, off, maxlen=512):
        d = self.d
        if off < 0 or off >= self.size:
            return None
        end = d.find(b"\0", off, off + maxlen)
        if end < 0:
            return None
        return d[off:end]

    def is_ident(self, s):
        return bool(s) and s[0] in IDSTART and all(c in IDCHARS for c in s)

    # -- export table ------------------------------------------------------
    def find_ksymtab(self):
        """Locate __ksymtab + __ksymtab_gpl (adjacent arrays of PREL32 triples).

        An entry is {s32 value_off; s32 name_off; s32 ns_off}, every field relative to its own
        address.  A candidate entry is one whose name field resolves to an identifier string.
        The export table is the longest chain of candidates with a stride of 12 bytes whose
        names are sorted (two sorted runs: normal, then GPL-only)."""
        d, size = self.d, self.size
        nwords = size // 4
        words = array.array("i")
        words.frombytes(d[:nwords * 4])
        ok = bytearray(nwords)
        for i in range(1, nwords - 1):
            t = i * 4 + words[i]
            if 0 < t < size and d[t] in IDSTART:
                ok[i] = 1
        chains = []
        seen = bytearray(nwords)
        for i in range(1, nwords - 1):
            if ok[i] and not seen[i]:
                j, cnt = i, 0
                while j < nwords and ok[j]:
                    seen[j] = 1
                    cnt += 1
                    j += 3
                if cnt >= 256:
                    chains.append((cnt, (i - 1) * 4))
        # A chain may start/end with stray candidates and other tables look similar (e.g.
        # __bug_table points to file names): in every chain keep the longest stretch of entries
        # whose name and namespace are both well-formed identifiers, then take the best chain.
        start, entries = 0, []
        for cnt, cstart in chains:
            cur = []
            for k in range(cnt + 1):
                o = cstart + 12 * k
                good = False
                if k < cnt:
                    v, n, ns = struct.unpack_from("<iii", d, o)
                    name = self.cstr(o + 4 + n)
                    nsname = self.cstr(o + 8 + ns)
                    good = (name is not None and nsname is not None and self.is_ident(name)
                            and (not nsname or self.is_ident(nsname)))
                if good:
                    cur.append((o, o + v, name, nsname, o + 4 + n))
                else:
                    if len(cur) > len(entries):
                        start, entries = cstart, cur
                    cur = []
        if len(entries) < 1000:
            die("could not locate __ksymtab in the Image")
        # split into the two sorted runs
        breaks = [k for k in range(1, len(entries)) if not entries[k - 1][2] < entries[k][2]]
        return start, entries, breaks

    def exports(self):
        start, entries, breaks = self.find_ksymtab()
        notes = []
        # the chain may have picked up stray leading/trailing candidates: keep the two longest
        # adjacent sorted runs
        bounds = [0] + breaks + [len(entries)]
        runs = [(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1)]
        if len(runs) < 2:
            die("__ksymtab: expected two sorted runs (normal + gpl), found %d" % len(runs))
        best = max(range(len(runs) - 1),
                   key=lambda i: (runs[i][1] - runs[i][0]) + (runs[i + 1][1] - runs[i + 1][0]))
        (a0, a1), (b0, b1) = runs[best], runs[best + 1]
        if len(runs) != 2:
            notes.append("ksymtab chain had %d sorted runs; kept the two longest adjacent ones" % len(runs))
        normal, gpl = entries[a0:a1], entries[b0:b1]
        n1, n2 = len(normal), len(gpl)
        ksymtab_off = normal[0][0]
        ksymtab_gpl_off = gpl[0][0]
        kcrctab_off = gpl[-1][0] + 12
        kcrctab_gpl_off = kcrctab_off + 4 * n1
        strings_off = kcrctab_gpl_off + 4 * n2
        min_name = min(e[4] for e in normal + gpl)
        layout_ok = (min_name == strings_off)
        crcs = struct.unpack_from("<%dI" % (n1 + n2), self.d, kcrctab_off)
        out = []
        for idx, (o, val, name, ns, _) in enumerate(normal + gpl):
            out.append(dict(name=name.decode(), crc=crcs[idx], gpl=idx >= n1,
                            ns=ns.decode(), value=val))
        info = dict(ksymtab=ksymtab_off, n=n1, ksymtab_gpl=ksymtab_gpl_off, n_gpl=n2,
                    kcrctab=kcrctab_off, kcrctab_gpl=kcrctab_gpl_off, strings=strings_off,
                    min_name=min_name, layout_ok=layout_ok, notes=notes)
        return out, info

    # -- sorted string-pointer arrays (GKI import/export policy lists) ------
    def find_sorted_ptr_arrays(self, base, minlen=64):
        d, size = self.d, self.size
        n = size // 8
        a = array.array("Q")
        a.frombytes(d[:n * 8])
        runs = []
        i = 0
        while i < n:
            v = a[i]
            if base <= v < base + size and d[v - base] in IDSTART:
                j, prev, names = i, None, []
                while j < n:
                    v = a[j]
                    if not base <= v < base + size:
                        break
                    s = self.cstr(v - base)
                    if s is None or not self.is_ident(s):
                        break
                    if prev is not None and not prev < s:
                        break
                    prev = s
                    names.append(s.decode())
                    j += 1
                if len(names) >= minlen:
                    runs.append((i * 8, names))
                i = j if j > i else i + 1
            else:
                i += 1
        return runs

    def find_btf(self):
        d = self.d
        pos = 0
        best = None
        while True:
            pos = d.find(b"\x9f\xeb\x01\x00\x18\x00\x00\x00", pos)
            if pos < 0:
                break
            type_off, type_len, str_off, str_len = struct.unpack_from("<IIII", d, pos + 8)
            total = 24 + max(type_off + type_len, str_off + str_len)
            if type_off == 0 and str_off == type_len and pos + total <= self.size:
                if best is None or total > best[1]:
                    best = (pos, total)
            pos += 4
        return best

    def banner(self):
        i = self.d.find(b"Linux version ")
        return self.cstr(i, 1024).decode(errors="replace").strip() if i >= 0 else ""

    def vermagic(self, release):
        i = self.d.find(release.encode() + b" SMP")
        return self.cstr(i).decode() if i >= 0 else ""


# --------------------------------------------------------------------------- ELF .ko

class Ko:
    def __init__(self, path):
        self.path = path
        d = open(path, "rb").read()
        self.signed = d.endswith(MODULE_SIG_STRING)
        self.d = d
        if d[:6] != b"\x7fELF\x02\x01":
            raise ValueError("not ELF64LE")
        (e_type, e_machine, _v, _entry, _phoff, shoff, _flags, _ehsz, _phentsz, _phnum,
         shentsz, shnum, shstrndx) = struct.unpack_from("<HHIQQQIHHHHHH", d, 16)
        if e_machine != 183 or e_type != 1:
            raise ValueError("not an aarch64 relocatable")
        self.sh = []
        for i in range(shnum):
            (name, typ, flags, addr, off, size, link, info, align, entsize) = struct.unpack_from(
                "<IIQQQQIIQQ", d, shoff + i * shentsz)
            self.sh.append(dict(name_off=name, type=typ, flags=flags, off=off, size=size,
                                link=link, info=info, align=align, entsize=entsize, idx=i))
        strsec = self.sh[shstrndx]
        for s in self.sh:
            s["name"] = self._str(strsec, s["name_off"])
        self.by_name = {}
        for s in self.sh:
            self.by_name.setdefault(s["name"], s)
        self.symtab = None
        for s in self.sh:
            if s["type"] == 2:      # SHT_SYMTAB
                self.symtab = s
        self.syms = []
        if self.symtab:
            strtab = self.sh[self.symtab["link"]]
            for i in range(self.symtab["size"] // 24):
                name, info, other, shndx, value, size = struct.unpack_from(
                    "<IBBHQQ", d, self.symtab["off"] + i * 24)
                self.syms.append((self._str(strtab, name), info, shndx, value, size))

    def _str(self, sec, off):
        start = sec["off"] + off
        end = self.d.find(b"\0", start)
        return self.d[start:end].decode(errors="replace")

    def data(self, sec):
        if sec["type"] == 8:        # SHT_NOBITS
            return b""
        return self.d[sec["off"]:sec["off"] + sec["size"]]

    def relas(self, target_name):
        sec = self.by_name.get(".rela" + target_name)
        out = []
        if not sec:
            return out
        for i in range(sec["size"] // 24):
            off, info, addend = struct.unpack_from("<QQq", self.d, sec["off"] + i * 24)
            out.append((off, info >> 32, info & 0xffffffff, addend))
        return out

    def modinfo(self):
        sec = self.by_name.get(".modinfo")
        out = collections.OrderedDict()
        if not sec:
            return out
        for item in self.data(sec).split(b"\0"):
            if b"=" in item:
                k, v = item.split(b"=", 1)
                out.setdefault(k.decode(), []).append(v.decode(errors="replace"))
        return out

    def imports(self):
        """Return {symbol: crc} from __versions and from __version_ext_{crcs,names}."""
        basic, ext = collections.OrderedDict(), collections.OrderedDict()
        sec = self.by_name.get("__versions")
        if sec:
            data = self.data(sec)
            for i in range(len(data) // 64):
                crc, = struct.unpack_from("<Q", data, i * 64)
                name = data[i * 64 + 8:i * 64 + 64].split(b"\0", 1)[0].decode()
                basic[name] = crc & 0xffffffff
        csec, nsec = self.by_name.get("__version_ext_crcs"), self.by_name.get("__version_ext_names")
        if csec and nsec:
            crcs = struct.unpack("<%dI" % (csec["size"] // 4), self.data(csec))
            names = self.data(nsec).split(b"\0")[:len(crcs)]
            for n, c in zip(names, crcs):
                ext[n.decode()] = c
        return basic, ext

    def undefined(self):
        return sorted({n for (n, info, shndx, _v, _s) in self.syms if shndx == 0 and n})

    def exports(self):
        """Return [(name, crc|None, gpl, namespace)] from __ksymtab{,_gpl} + __kcrctab{,_gpl}."""
        out = []
        for suffix, gpl in (("", False), ("_gpl", True)):
            ksec = self.by_name.get("__ksymtab" + suffix)
            if not ksec or not ksec["size"]:
                continue
            n = ksec["size"] // 12
            csec = self.by_name.get("__kcrctab" + suffix)
            crcs = struct.unpack("<%dI" % n, self.data(csec)) if csec and csec["size"] == 4 * n else None
            names, nss = [None] * n, [""] * n
            for off, symidx, _rtype, addend in self.relas("__ksymtab" + suffix):
                idx, field = off // 12, (off % 12) // 4
                if field == 0:
                    continue
                sname, _info, shndx, value, _size = self.syms[symidx]
                tsec = self.sh[shndx]
                start = tsec["off"] + value + addend
                end = self.d.find(b"\0", start)
                s = self.d[start:end].decode(errors="replace")
                if field == 1:
                    names[idx] = s
                else:
                    nss[idx] = s
            for i in range(n):
                out.append((names[i], crcs[i] if crcs else None, gpl, nss[i]))
        return out

    def this_module(self):
        sec = self.by_name.get(".gnu.linkonce.this_module")
        if not sec:
            return None
        init_off = exit_off = None
        for off, symidx, _rtype, _addend in self.relas(".gnu.linkonce.this_module"):
            sname = self.syms[symidx][0]
            if sname == "init_module":
                init_off = off
            elif sname == "cleanup_module":
                exit_off = off
        name = self.data(sec)[24:24 + 56].split(b"\0", 1)[0].decode(errors="replace")
        return dict(size=sec["size"], align=sec["align"], init=init_off, exit=exit_off, name=name)


# --------------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", required=True)
    ap.add_argument("--moddir", action="append", default=[], help="LABEL=DIR (repeatable)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--kimage-vaddr", type=lambda x: int(x, 0), default=0xffffffc080000000,
                    help="link address of the Image (KIMAGE_VADDR for VA_BITS=39)")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    rep = []

    def say(s=""):
        rep.append(s)

    # ---- Image
    img = Image(args.image)
    banner = img.banner()
    release = banner.split()[2] if banner else ""
    say("== Image")
    say("file size 0x%x, header image_size 0x%x, text_offset 0x%x" % (img.size, img.image_size, img.text_offset))
    say("banner: %s" % banner)
    say("vermagic string in Image: %s" % img.vermagic(release))
    exports, info = img.exports()
    say("__ksymtab      @0x%x  %d entries" % (info["ksymtab"], info["n"]))
    say("__ksymtab_gpl  @0x%x  %d entries" % (info["ksymtab_gpl"], info["n_gpl"]))
    say("__kcrctab      @0x%x  (derived: end of __ksymtab_gpl)" % info["kcrctab"])
    say("__kcrctab_gpl  @0x%x" % info["kcrctab_gpl"])
    say("__ksymtab_strings starts @0x%x; lowest name pointer 0x%x -> layout check %s" % (
        info["strings"], info["min_name"], "OK" if info["layout_ok"] else "MISMATCH"))
    for n in info["notes"]:
        say("note: " + n)
    if not info["layout_ok"]:
        die("export table layout check failed (kcrctab would not be parallel to ksymtab)")
    vmlinux = {e["name"]: e for e in exports}
    if len(vmlinux) != len(exports):
        die("duplicate names in the Image export table")
    say("Image exports: %d (%d normal, %d GPL-only, %d with a namespace)" % (
        len(exports), info["n"], info["n_gpl"], sum(1 for e in exports if e["ns"])))

    arrays = img.find_sorted_ptr_arrays(args.kimage_vaddr)
    permitted, protected = [], []
    say("")
    say("== sorted string-pointer arrays (KIMAGE_VADDR 0x%x)" % args.kimage_vaddr)
    for off, names in arrays:
        in_vmlinux = sum(1 for n in names if n in vmlinux)
        say("array @0x%x: %d entries, %d of them are Image exports; first %s last %s" % (
            off, len(names), in_vmlinux, names[0], names[-1]))
    # permitted_symbol_imports: the big one, mostly Image exports.
    # protected_symbol_exports: none of its entries is an Image export (they come from GKI modules).
    for off, names in arrays:
        in_vmlinux = sum(1 for n in names if n in vmlinux)
        if in_vmlinux > len(names) // 2 and len(names) > len(permitted):
            permitted, permitted_off = names, off
    for off, names in arrays:
        in_vmlinux = sum(1 for n in names if n in vmlinux)
        if in_vmlinux == 0 and len(names) > len(protected):
            protected, protected_off = names, off
    if permitted:
        cnt_pat = struct.pack("<QQ", len(protected), len(permitted))
        cpos = img.d.find(cnt_pat)
        say("permitted_symbol_imports[] @0x%x: %d entries" % (permitted_off, len(permitted)))
        if protected:
            say("protected_symbol_exports[] @0x%x: %d entries" % (protected_off, len(protected)))
        say("u64 pair {protected count, permitted count} found in Image data: %s" % (
            ("@0x%x" % cpos) if cpos >= 0 else "NOT FOUND"))
    else:
        say("permitted_symbol_imports[] NOT FOUND")
    permitted_set, protected_set = set(permitted), set(protected)

    btf = img.find_btf()
    if btf:
        with open(os.path.join(args.out, "stock-vmlinux.btf"), "wb") as f:
            f.write(img.d[btf[0]:btf[0] + btf[1]])
        say("raw BTF @0x%x size 0x%x -> stock-vmlinux.btf" % btf)

    # ---- modules
    mods = []          # dict per module file
    for spec in args.moddir:
        label, _, mdir = spec.partition("=")
        for root, _dirs, files in sorted(os.walk(mdir)):
            for fn in sorted(files):
                if not fn.endswith(".ko"):
                    continue
                path = os.path.join(root, fn)
                try:
                    ko = Ko(path)
                except ValueError as e:
                    say("skip %s: %s" % (path, e))
                    continue
                mi = ko.modinfo()
                basic, ext = ko.imports()
                tm = ko.this_module()
                mods.append(dict(label=label, file=fn, name=(mi.get("name") or [fn[:-3]])[0],
                                 signed=ko.signed, vermagic=(mi.get("vermagic") or [""])[0],
                                 depends=(mi.get("depends") or [""])[0],
                                 basic=basic, ext=ext, undefined=ko.undefined(),
                                 exports=ko.exports(), tm=tm,
                                 scmversion=(mi.get("scmversion") or [""])[0],
                                 import_ns=mi.get("import_ns") or [],
                                 has_btf=".BTF" in ko.by_name,
                                 sections={s["name"] for s in ko.sh}))

    say("")
    say("== stock modules")
    by_label = collections.Counter(m["label"] for m in mods)
    for label, cnt in by_label.items():
        signed = sum(1 for m in mods if m["label"] == label and m["signed"])
        say("%s: %d modules, %d signed" % (label, cnt, signed))
    vm = collections.Counter(m["vermagic"] for m in mods)
    for v, c in vm.most_common():
        say("vermagic x%d: %s" % (c, v))
    tmsz = collections.Counter((m["tm"]["size"], m["tm"]["align"], m["tm"]["init"], m["tm"]["exit"])
                               for m in mods if m["tm"])
    for (size, align, init, exit_), c in tmsz.most_common():
        say(".gnu.linkonce.this_module x%d: size %#x align %d, init_module reloc @%s, cleanup_module reloc @%s" % (
            c, size, align, hex(init) if init is not None else "-", hex(exit_) if exit_ is not None else "-"))
    say("modules with .BTF: %d; with __version_ext_crcs: %d; with __versions: %d" % (
        sum(1 for m in mods if m["has_btf"]),
        sum(1 for m in mods if "__version_ext_crcs" in m["sections"]),
        sum(1 for m in mods if "__versions" in m["sections"])))

    # module export table (dedupe identical modules that exist in several dirs)
    modexp = {}        # name -> dict
    conflicts = []
    for m in mods:
        for (name, crc, gpl, ns) in m["exports"]:
            if name is None:
                conflicts.append("unresolved export name in %s/%s" % (m["label"], m["file"]))
                continue
            e = modexp.get(name)
            if e is None:
                modexp[name] = dict(name=name, crc=crc, gpl=gpl, ns=ns, module=m["name"],
                                    signed=m["signed"], labels=[m["label"]])
            else:
                if e["module"] == m["name"] and e["crc"] == crc:
                    if m["label"] not in e["labels"]:
                        e["labels"].append(m["label"])
                else:
                    conflicts.append("export %s: %s crc %s vs %s crc %s" % (
                        name, e["module"], e["crc"], m["name"], crc))
    say("module exports: %d distinct symbols (%d from signed modules, %d from unsigned)" % (
        len(modexp), sum(1 for e in modexp.values() if e["signed"]),
        sum(1 for e in modexp.values() if not e["signed"])))
    for c in conflicts[:20]:
        say("CONFLICT: " + c)
    dup_with_vmlinux = sorted(set(modexp) & set(vmlinux))
    say("symbols exported both by the Image and by a module: %d %s" % (
        len(dup_with_vmlinux), " ".join(dup_with_vmlinux[:10])))

    # ---- cross-check imports
    say("")
    say("== cross-check: __versions of every stock module against the recovered export tables")
    stats = collections.Counter()
    imp_rows = []
    harvested = {}     # name -> set of crcs seen in __versions
    mism = []
    unresolved = collections.Counter()
    for m in mods:
        basic, ext = m["basic"], m["ext"]
        names = list(ext) if ext else list(basic)
        for name in basic:
            if ext and name in ext and ext[name] != basic[name]:
                mism.append("%s/%s: basic vs ext CRC differ for %s" % (m["label"], m["file"], name))
        if ext:
            long_only = [n for n in ext if n not in basic]
            stats["ext_only_names"] += len(long_only)
        und = set(m["undefined"])
        vers = set(names)
        stats["undefined_without_version"] += len(und - vers)
        stats["version_without_undefined"] += len(vers - und - {"module_layout"})
        for name in names:
            crc = ext[name] if ext else basic[name]
            harvested.setdefault(name, set()).add(crc)
            if name in vmlinux:
                prov = "vmlinux"
                good = vmlinux[name]["crc"] == crc
            elif name in modexp:
                prov = modexp[name]["module"]
                good = modexp[name]["crc"] == crc
            else:
                prov, good = "?", None
            if good is None:
                stats["unresolved"] += 1
                unresolved[name] += 1
            elif good:
                stats["match_" + ("vmlinux" if prov == "vmlinux" else "module")] += 1
            else:
                stats["mismatch"] += 1
                mism.append("%s/%s: %s crc %#x but %s exports %#x" % (
                    m["label"], m["file"], name, crc, prov,
                    vmlinux[name]["crc"] if prov == "vmlinux" else modexp[name]["crc"]))
            imp_rows.append((m["label"], m["name"], name, crc, prov,
                             "ok" if good else ("unresolved" if good is None else "MISMATCH")))
    say("import records checked: %d" % len(imp_rows))
    for k in sorted(stats):
        say("  %s: %d" % (k, stats[k]))
    for s in mism[:40]:
        say("  MISMATCH: " + s)
    if unresolved:
        say("  unresolved symbols (not exported by the Image nor by any stock module): %d distinct" % len(unresolved))
        for n, c in unresolved.most_common(40):
            say("    %s (x%d)" % (n, c))
    multi = {n: c for n, c in harvested.items() if len(c) > 1}
    say("symbols seen with more than one CRC across modules: %d" % len(multi))
    hv = set(harvested)
    say("distinct symbols harvested from __versions (route a): %d; of these Image exports: %d, module exports: %d" % (
        len(hv), len(hv & set(vmlinux)), len(hv & set(modexp))))
    say("Image exports never imported by any stock module (only recoverable by route b): %d" % (
        len(set(vmlinux) - hv)))

    # ---- GKI policy lists vs tables
    say("")
    say("== GKI import/export policy lists embedded in the Image")
    if permitted:
        say("permitted imports: %d; of these exported by the Image: %d, by signed (GKI) modules: %d, by unsigned modules: %d, not exported anywhere we can see: %d" % (
            len(permitted),
            sum(1 for n in permitted if n in vmlinux),
            sum(1 for n in permitted if n in modexp and modexp[n]["signed"]),
            sum(1 for n in permitted if n in modexp and not modexp[n]["signed"]),
            sum(1 for n in permitted if n not in vmlinux and n not in modexp)))
        notperm = sorted(n for n in vmlinux if n not in permitted_set)
        say("Image exports NOT in the permitted list (exported only for GKI modules; an unsigned module gets 'Protected symbol'): %d" % len(notperm))
        signed_exp = [e for e in modexp.values() if e["signed"]]
        say("exports of signed modules: %d, of which permitted for unsigned importers: %d" % (
            len(signed_exp), sum(1 for e in signed_exp if e["name"] in permitted_set)))
        vendor_imports_not_permitted = collections.Counter()
        for (label, mname, name, crc, prov, st) in imp_rows:
            m_signed = any(mm["name"] == mname and mm["signed"] for mm in mods)
            if not m_signed and (prov == "vmlinux" or (prov in {e["module"] for e in signed_exp} and name in modexp and modexp[name]["signed"])):
                if name not in permitted_set:
                    vendor_imports_not_permitted[name] += 1
        say("imports of unsigned stock modules that resolve to Image/GKI-module symbols outside the permitted list: %d %s" % (
            len(vendor_imports_not_permitted), " ".join(list(vendor_imports_not_permitted)[:10])))
    if protected:
        say("protected exports: %d; exported by signed stock modules: %d; by the Image: %d; by unsigned modules: %d" % (
            len(protected),
            sum(1 for n in protected if n in modexp and modexp[n]["signed"]),
            sum(1 for n in protected if n in vmlinux),
            sum(1 for n in protected if n in modexp and not modexp[n]["signed"])))

    # ---- write outputs
    def w(name, lines):
        with open(os.path.join(args.out, name), "w") as f:
            f.write("\n".join(lines) + "\n")

    w("stock-exports.tsv",
      ["#name\tcrc\tgpl_only\tnamespace\towner\tunsigned_may_import\timage_offset"] +
      ["%s\t0x%08x\t%d\t%s\tvmlinux\t%d\t0x%x" % (
          e["name"], e["crc"], 1 if e["gpl"] else 0, e["ns"],
          1 if (not permitted or e["name"] in permitted_set) else 0, e["value"])
       for e in sorted(exports, key=lambda e: e["name"])])
    w("stock-module-exports.tsv",
      ["#name\tcrc\tgpl_only\tnamespace\towner\tunsigned_may_import\towner_signed\tunsigned_may_export\tfound_in"] +
      ["%s\t%s\t%d\t%s\t%s\t%d\t%d\t%d\t%s" % (
          e["name"], ("0x%08x" % e["crc"]) if e["crc"] is not None else "-", 1 if e["gpl"] else 0,
          e["ns"], e["module"],
          1 if (not e["signed"] or not permitted or e["name"] in permitted_set) else 0,
          1 if e["signed"] else 0,
          0 if e["name"] in protected_set else 1,
          ",".join(e["labels"]))
       for e in sorted(modexp.values(), key=lambda e: e["name"])])
    w("stock-module-imports.tsv",
      ["#location\tmodule\tsymbol\tcrc\tprovider\tstatus"] +
      ["%s\t%s\t%s\t0x%08x\t%s\t%s" % r for r in imp_rows])
    w("stock-modules.tsv",
      ["#location\tfile\tname\tsigned\tthis_module_size\tinit_reloc\texit_reloc\tn_imports\tn_exports\tdepends\tvermagic"] +
      ["%s\t%s\t%s\t%d\t%s\t%s\t%s\t%d\t%d\t%s\t%s" % (
          m["label"], m["file"], m["name"], 1 if m["signed"] else 0,
          hex(m["tm"]["size"]) if m["tm"] else "-",
          hex(m["tm"]["init"]) if m["tm"] and m["tm"]["init"] is not None else "-",
          hex(m["tm"]["exit"]) if m["tm"] and m["tm"]["exit"] is not None else "-",
          len(m["ext"] or m["basic"]), len(m["exports"]), m["depends"], m["vermagic"])
       for m in mods])
    if permitted:
        w("stock-permitted-imports.txt", permitted)
    if protected:
        w("stock-protected-exports.txt", protected)

    # Module.symvers: crc, symbol, module, export type, namespace
    lines = []
    for e in sorted(exports, key=lambda e: e["name"]):
        lines.append("0x%08x\t%s\tvmlinux\t%s\t%s" % (
            e["crc"], e["name"], "EXPORT_SYMBOL_GPL" if e["gpl"] else "EXPORT_SYMBOL", e["ns"]))
    skipped = 0
    for e in sorted(modexp.values(), key=lambda e: e["name"]):
        if e["name"] in vmlinux or e["crc"] is None:
            skipped += 1
            continue
        lines.append("0x%08x\t%s\tstock/%s\t%s\t%s" % (
            e["crc"], e["name"], e["module"], "EXPORT_SYMBOL_GPL" if e["gpl"] else "EXPORT_SYMBOL", e["ns"]))
    w("Module.symvers", lines)
    say("")
    say("== outputs")
    say("Module.symvers: %d lines (%d Image exports + %d module exports; %d module exports skipped)" % (
        len(lines), len(exports), len(lines) - len(exports), skipped))
    ok = (not mism) and info["layout_ok"] and not conflicts
    say("RESULT: %s" % ("OK - every CRC recorded in the stock modules agrees with the recovered tables"
                        if ok else "CHECK FAILED - see MISMATCH/CONFLICT lines"))
    w("stock-abi-report.txt", rep)
    sys.stdout.write("\n".join(rep) + "\n")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
