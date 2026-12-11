#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""API availability for UNSIGNED out-of-tree modules on the stock GKI kernel.

  api_table.py --abi out/modbuild FAMILIES.txt > table.md

For every symbol: who exports it (Image / signed GKI module / unsigned vendor module / nobody),
GPL-only, and whether an unsigned module may import it (GKI rule: owner unsigned, or the symbol
is in the permitted list embedded in the Image; otherwise insmod fails with
"Protected symbol: <sym> (err -13)").
"""
import argparse
import os


def read_tsv(path):
    rows, hdr = [], None
    for line in open(path):
        f = line.rstrip("\n").split("\t")
        if line.startswith("#"):
            hdr = [h.lstrip("#") for h in f]
            continue
        rows.append(dict(zip(hdr, f)))
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--abi", required=True)
    ap.add_argument("--absent-info", help="lines 'sym export_in_src=FILE|- inline_or_macro=FILE|-' "
                    "from a grep of the ACK source (api/make-table.sh)")
    ap.add_argument("families")
    a = ap.parse_args()
    img = {r["name"]: r for r in read_tsv(os.path.join(a.abi, "stock-exports.tsv"))}
    mod = {}
    for r in read_tsv(os.path.join(a.abi, "stock-module-exports.tsv")):
        mod.setdefault(r["name"], r)
    permitted = set(open(os.path.join(a.abi, "stock-permitted-imports.txt")).read().split())
    why = {}
    if a.absent_info:
        for line in open(a.absent_info):
            f = line.split()
            if len(f) == 3:
                exp, inl = f[1].split("=", 1)[1], f[2].split("=", 1)[1]
                if exp != "-":
                    why[f[0]] = "trimmed: EXPORT in ACK source (%s), not in the stock Image" % exp
                elif inl != "-":
                    why[f[0]] = "inline/macro in 6.12 headers (%s)" % inl
                else:
                    why[f[0]] = "not in this kernel version"
    tot = {"ok": 0, "gki": 0, "vendor": 0, "protected": 0, "absent": 0}
    print("| family | usable by unsigned modules | not usable / not exported |")
    print("|---|---|---|")
    for line in open(a.families):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        fam, syms = line.split(":", 1)
        good, bad = [], []
        for s in syms.split():
            if s in img:
                r = img[s]
                gpl = "ᴳ" if r["gpl_only"] == "1" else ""
                if s in permitted:
                    good.append("`%s`%s" % (s, gpl))
                    tot["ok"] += 1
                else:
                    bad.append("`%s` (Image, protected)" % s)
                    tot["protected"] += 1
            elif s in mod:
                r = mod[s]
                gpl = "ᴳ" if r["gpl_only"] == "1" else ""
                if r["owner_signed"] == "1":
                    if s in permitted:
                        good.append("`%s`%s (GKI module %s)" % (s, gpl, r["owner"]))
                        tot["gki"] += 1
                    else:
                        bad.append("`%s` (GKI module %s, protected)" % (s, r["owner"]))
                        tot["protected"] += 1
                else:
                    good.append("`%s`%s (vendor module %s)" % (s, gpl, r["owner"]))
                    tot["vendor"] += 1
            else:
                bad.append("`%s` (%s)" % (s, why.get(s, "not exported")))
                tot["absent"] += 1
        print("| %s | %s | %s |" % (fam, ", ".join(good) or "-", ", ".join(bad) or "-"))
    print()
    print("ᴳ = EXPORT_SYMBOL_GPL (the module must be GPL-compatible).  Totals: %d Image exports usable, "
          "%d usable from signed GKI modules (load that module first), %d from unsigned vendor modules, "
          "%d protected, %d not exported." % (tot["ok"], tot["gki"], tot["vendor"], tot["protected"],
                                             tot["absent"]))


if __name__ == "__main__":
    main()
