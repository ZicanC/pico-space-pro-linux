#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
#
# check-crc.py - modversion self-check of the clean-room driver set.
#
#   check-crc.py --symvers FILE [--symvers FILE ...] KO [KO ...]
#
# For every .ko, reads its __versions table (struct modversion_info: unsigned long crc;
# char name[56], arm64 little endian) and compares each imported symbol that one of the
# given Module.symvers files exports (our own psl_* modules, the stock copro_pcie fragment)
# with the CRC recorded there. Symbols not exported by any given file (vmlinux, signed
# modules) are not checked. Prints one line per .ko; exit 1 on any mismatch, 2 on an
# unreadable input. Pure stdlib, runs on the host.
import struct
import sys


def sections(data):
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        raise ValueError("not an ELF64 little-endian file")
    shoff, = struct.unpack_from("<Q", data, 0x28)
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", data, 0x3A)
    hdrs = []
    for i in range(shnum):
        o = shoff + i * shentsize
        name, typ, flags, addr, off, size = struct.unpack_from("<IIQQQQ", data, o)
        hdrs.append((name, typ, off, size))
    stroff, strsize = hdrs[shstrndx][2], hdrs[shstrndx][3]
    strtab = data[stroff:stroff + strsize]
    out = {}
    for name, typ, off, size in hdrs:
        end = strtab.find(b"\0", name)
        out[strtab[name:end].decode()] = (typ, off, size)
    return out


def versions(path):
    data = open(path, "rb").read()
    secs = sections(data)
    if "__versions" not in secs:
        return {}
    typ, off, size = secs["__versions"]
    res = {}
    for o in range(off, off + size, 64):
        crc, = struct.unpack_from("<Q", data, o)
        raw = data[o + 8:o + 64]
        res[raw.split(b"\0", 1)[0].decode()] = crc & 0xFFFFFFFF
    return res


def main(argv):
    symvers, kos = [], []
    i = 0
    while i < len(argv):
        if argv[i] == "--symvers":
            symvers.append(argv[i + 1])
            i += 2
        else:
            kos.append(argv[i])
            i += 1
    if not kos:
        print(__doc__ or "usage: check-crc.py --symvers F ... KO ...", file=sys.stderr)
        return 2
    exp = {}
    for f in symvers:
        try:
            for line in open(f):
                p = line.rstrip("\n").split("\t")
                if len(p) >= 3 and p[0].startswith("0x"):
                    exp[p[1]] = (int(p[0], 16), f)
        except OSError as e:
            print(f"crc: cannot read {f}: {e}", file=sys.stderr)
            return 2
    bad = 0
    for ko in kos:
        try:
            v = versions(ko)
        except (OSError, ValueError, struct.error) as e:
            print(f"crc: {ko}: unreadable: {e}")
            return 2
        checked, miss = 0, []
        for sym, crc in sorted(v.items()):
            if sym not in exp:
                continue
            checked += 1
            if exp[sym][0] != crc:
                miss.append(f"{sym} ko=0x{crc:08x} symvers=0x{exp[sym][0]:08x}")
        name = ko.rsplit("/", 1)[-1]
        if miss:
            bad += 1
            print(f"crc: {name}: MISMATCH {len(miss)}/{checked}: " + "; ".join(miss))
        else:
            print(f"crc: {name}: ok ({checked} chained import(s) checked, {len(v)} versioned)")
    print(f"CRC-CHECK: {'FAIL' if bad else 'PASS'} {len(kos)} module(s), {bad} with mismatches")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
