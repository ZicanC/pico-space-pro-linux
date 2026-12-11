#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Static load-compatibility check of out-of-tree .ko files against the stock GKI kernel.

  check_ko.py --abi DIR --ref-ko STOCK.ko [--extra-symvers FILE ...] [--kcfi-expect FILE]
              KO ...

--abi DIR       output of stock_abi.py (Module.symvers, stock-exports.tsv,
                stock-module-exports.tsv, stock-modules.tsv, stock-permitted-imports.txt,
                stock-protected-exports.txt)
--ref-ko        a stock vendor module used as layout reference (struct module size, init/exit
                relocation offsets, .note.gnu.property, kCFI ids of init_module/cleanup_module)
--extra-symvers Module.symvers of other out-of-tree (unsigned) modules this one imports from
--kcfi-expect   lines "function mangled-type-name": the kCFI id in front of the function
                must equal kcfi_hash(mangled-type-name)

Each check prints OK/FAIL lines; the exit status is 1 if any FAIL was printed.
What is checked, and why (the kernel-side check that would fail is given in brackets):
  vermagic          identical string                                [same_magic -> ENOEXEC]
  this_module       size, alignment, init/exit offsets as stock    [layout of struct module]
  gnu.property      identical AArch64 feature note (BTI/PAC)
  import CRCs       every __versions / __version_ext entry equals the stock CRC
                                                                    [check_version -> EINVAL]
  import policy     every undefined symbol is exported by the stock kernel or a module and,
                    if its owner is signed (Image or GKI module), is in the permitted list
                                                                    [resolve_symbol -> EACCES]
  export policy     no export is protected or duplicates an Image export
                                                                    [verify_exported_symbols]
  name              not the name of a signed GKI module (no kernel check found, avoided anyway)
  kCFI              ids in front of init_module/cleanup_module equal those of --ref-ko;
                    optional per-function expectations                [CFI failure -> panic]
"""
import argparse
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from stock_abi import Ko  # noqa: E402
from kcfi_hash import kcfi_id  # noqa: E402

fails = 0


def say(ok, what, detail=""):
    global fails
    if not ok:
        fails += 1
    print("  %-4s %-14s %s" % ("OK" if ok else "FAIL", what, detail))


def read_symvers(path, out, origin):
    for line in open(path):
        f = line.rstrip("\n").split("\t")
        if len(f) < 4 or not f[0].startswith("0x"):
            continue
        out.setdefault(f[1], (int(f[0], 16), f[2], origin))


def read_tsv(path):
    rows = []
    hdr = None
    for line in open(path):
        f = line.rstrip("\n").split("\t")
        if line.startswith("#"):
            hdr = [h.lstrip("#") for h in f]
            continue
        rows.append(dict(zip(hdr, f)))
    return rows


def func_kcfi(ko, name):
    """kCFI id = the 32-bit word immediately in front of the function (no patchable entries)."""
    for (sname, info, shndx, value, _size) in ko.syms:
        if sname == name and (info & 0xf) == 2 and 0 < shndx < len(ko.sh) and value >= 4:
            sec = ko.sh[shndx]
            return struct.unpack_from("<I", ko.d, sec["off"] + value - 4)[0]
    return None


def init_exit_targets(ko):
    """Resolve init_module/cleanup_module (aliases) to the functions they point at."""
    out = {}
    for (sname, info, shndx, value, _size) in ko.syms:
        if sname in ("init_module", "cleanup_module") and shndx:
            out[sname] = func_kcfi(ko, sname)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--abi", required=True)
    ap.add_argument("--ref-ko", required=True)
    ap.add_argument("--extra-symvers", action="append", default=[])
    ap.add_argument("--kcfi-expect")
    ap.add_argument("kos", nargs="+")
    a = ap.parse_args()

    symvers = {}
    read_symvers(os.path.join(a.abi, "Module.symvers"), symvers, "stock")
    extra = {}
    for f in a.extra_symvers:
        read_symvers(f, extra, "extra")
    permitted = set(open(os.path.join(a.abi, "stock-permitted-imports.txt")).read().split())
    protected = set(open(os.path.join(a.abi, "stock-protected-exports.txt")).read().split())
    img = {r["name"]: r for r in read_tsv(os.path.join(a.abi, "stock-exports.tsv"))}
    modexp = {}
    for r in read_tsv(os.path.join(a.abi, "stock-module-exports.tsv")):
        modexp.setdefault(r["name"], r)
    signed_names = set()
    for r in read_tsv(os.path.join(a.abi, "stock-modules.tsv")):
        if r["signed"] == "1":
            signed_names.add(r["name"].replace("-", "_"))
    expect = {}
    if a.kcfi_expect:
        for line in open(a.kcfi_expect):
            line = line.split("#", 1)[0].split()
            if len(line) == 2:
                expect[line[0]] = line[1]

    ref = Ko(a.ref_ko)
    ref_vermagic = ref.modinfo()["vermagic"][0]
    ref_tm = ref.this_module()
    ref_prop = ref.data(ref.by_name[".note.gnu.property"]) if ".note.gnu.property" in ref.by_name else b""
    ref_ie = init_exit_targets(ref)

    for path in a.kos:
        ko = Ko(path)
        mi = ko.modinfo()
        name = mi.get("name", ["?"])[0]
        print("== %s (name %s)" % (os.path.basename(path), name))
        vm = mi.get("vermagic", [""])[0]
        say(vm == ref_vermagic, "vermagic", repr(vm))
        tm = ko.this_module()
        ok = tm is not None and all(tm[k] == ref_tm[k] for k in ("size", "align")) \
            and (tm["init"] in (None, ref_tm["init"])) and (tm["exit"] in (None, ref_tm["exit"]))
        say(ok, "this_module", "size 0x%x align %d init@%s exit@%s (stock: 0x%x %d %s %s)" % (
            tm["size"], tm["align"], hex(tm["init"]) if tm["init"] is not None else "-",
            hex(tm["exit"]) if tm["exit"] is not None else "-", ref_tm["size"], ref_tm["align"],
            hex(ref_tm["init"]), hex(ref_tm["exit"])))
        prop = ko.data(ko.by_name[".note.gnu.property"]) if ".note.gnu.property" in ko.by_name else b""
        say(prop == ref_prop, "gnu.property", prop.hex())
        say(not ko.signed, "signature", "unsigned (as expected for out-of-tree modules)")
        say(name.replace("-", "_") not in signed_names, "name",
            "not a signed GKI module name" if name.replace("-", "_") not in signed_names
            else "collides with signed GKI module %s" % name)

        # ---- imports
        basic, ext = ko.imports()
        vers = dict(ext)
        vers.update(basic)
        undef = [s for s in ko.undefined() if s not in ("",)]
        n_ok = 0
        for s in undef:
            if s in extra:
                exp, owner, origin = extra[s]
                kind = "out-of-tree module (unsigned)"
                allowed = True
            elif s in symvers:
                exp, owner, origin = symvers[s]
                if owner == "vmlinux":
                    allowed = s in permitted
                    kind = "Image"
                else:
                    r = modexp.get(s)
                    signed = r is not None and r.get("owner_signed") == "1"
                    allowed = (not signed) or s in permitted
                    kind = "%s module %s" % ("signed GKI" if signed else "unsigned vendor", owner)
            else:
                say(False, "import", "%s: not exported by the stock kernel or any stock module "
                    "[Unknown symbol, ENOENT]" % s)
                continue
            if s not in vers:
                say(False, "import", "%s: no CRC recorded in __versions" % s)
                continue
            if vers[s] != exp:
                say(False, "import", "%s: CRC 0x%08x, provider has 0x%08x [disagrees about version, "
                    "EINVAL]" % (s, vers[s], exp))
                continue
            if not allowed:
                say(False, "import", "%s: owned by %s and not in the permitted list "
                    "[Protected symbol, EACCES]" % (s, kind))
                continue
            n_ok += 1
        say(n_ok == len(undef), "imports", "%d/%d resolve with matching CRC and are permitted" % (
            n_ok, len(undef)))

        # ---- exports
        exps = ko.exports()
        for (s, crc, gpl, ns) in exps:
            if s in protected:
                say(False, "export", "%s is a protected export [exports protected symbol, EACCES]" % s)
            elif s in img:
                say(False, "export", "%s duplicates an Image export [exports duplicate symbol, ENOEXEC]" % s)
            elif s in symvers:
                exp = symvers[s][0]
                say(crc == exp, "export", "%s replaces the export of stock module %s: CRC %s, stock "
                    "importers expect 0x%08x" % (s, symvers[s][1], "0x%08x" % crc if crc is not None
                                                 else "none", exp))
            else:
                say(True, "export", "%s%s crc %s%s" % (s, " (GPL)" if gpl else "",
                                                     "0x%08x" % crc if crc is not None else "none",
                                                     " ns " + ns if ns else ""))

        # ---- kCFI
        ie = init_exit_targets(ko)
        for k in ("init_module", "cleanup_module"):
            if k in ie:
                say(ie[k] == ref_ie.get(k), "kcfi", "%s id 0x%08x (stock %s: 0x%08x)" % (
                    k, ie[k], os.path.basename(a.ref_ko), ref_ie.get(k) or 0))
        for fn, mangled in sorted(expect.items()):
            got = func_kcfi(ko, fn)
            if got is None:
                continue
            want = kcfi_id(mangled)
            say(got == want, "kcfi", "%s id 0x%08x, expected 0x%08x for %s" % (fn, got, want, mangled))
    print("RESULT: %s (%d failure%s)" % ("OK" if not fails else "FAIL", fails, "" if fails == 1 else "s"))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
