#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Cross-check kCFI type ids between our modules and the stock modules.

  kcfi_stock_scan.py --expect FILE [--expect FILE ...] --ours KO [--ours KO ...] STOCK_DIR ...

For every (function, mangled type) of the --expect files the id is computed (kcfi_hash) and
looked up in front of the functions of every stock module in STOCK_DIRs.  The output shows, per
type, the id our module carries, how many stock functions carry the same id and a few of their
names (stock modules keep their local symbol names), e.g. stock *_probe functions for
int (struct platform_device *).  Same id in a stock function of the same kind = the stock
compiler produced the same id for that type.
"""
import argparse
import collections
import glob
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from stock_abi import Ko  # noqa: E402
from kcfi_hash import kcfi_id  # noqa: E402


def func_ids(ko):
    out = {}
    for (name, info, shndx, value, _size) in ko.syms:
        if (info & 0xf) == 2 and 0 < shndx < len(ko.sh) and value >= 4 and name:
            sec = ko.sh[shndx]
            if sec["type"] == 8 or not (sec["flags"] & 4):     # NOBITS / not executable
                continue
            out[name] = struct.unpack_from("<I", ko.d, sec["off"] + value - 4)[0]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--expect", action="append", required=True)
    ap.add_argument("--ours", action="append", required=True)
    ap.add_argument("dirs", nargs="+")
    a = ap.parse_args()
    types = collections.OrderedDict()          # mangled -> [our function names]
    for f in a.expect:
        for line in open(f):
            line = line.split("#", 1)[0].split()
            if len(line) == 2:
                types.setdefault(line[1], []).append(line[0])
    ours = {}
    for k in a.ours:
        for n, v in func_ids(Ko(k)).items():
            ours[n] = v
    by_id = collections.defaultdict(list)       # id -> [(module, function)]
    nmod = nfunc = 0
    for d in a.dirs:
        for k in sorted(glob.glob(os.path.join(d, "*.ko"))):
            try:
                ko = Ko(k)
            except ValueError:
                continue
            nmod += 1
            for n, v in func_ids(ko).items():
                nfunc += 1
                by_id[v].append((os.path.basename(k)[:-3], n))
    print("stock modules scanned: %d, functions: %d" % (nmod, nfunc))
    bad = 0
    for mangled, fns in types.items():
        want = kcfi_id(mangled)
        got = sorted({ours.get(f) for f in fns if f in ours})
        hits = by_id.get(want, [])
        ok = got == [want]
        bad += 0 if ok else 1
        ex = ", ".join("%s:%s" % (m, n) for m, n in hits[:4])
        print("%s 0x%08x %-58s ours(%s)=%s  stock functions with this id: %d  e.g. %s" % (
            "OK  " if ok else "FAIL", want, mangled, ",".join(fns),
            ",".join("0x%08x" % g for g in got if g is not None) or "-", len(hits), ex or "-"))
    print("RESULT: %s" % ("OK" if not bad else "FAIL (%d)" % bad))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
