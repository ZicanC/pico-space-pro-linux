#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Give the exports of an out-of-tree module the CRCs that stock importers expect.

With CONFIG_GENDWARFKSYMS the CRC of an export is a hash over the DWARF type expansion of its
declaration (the symbol name is not part of it: msm_pcie_register_event and
msm_pcie_deregister_event share one CRC).  kbuild stores the result as "#SYMVER <name> <crc>"
lines in the object's .cmd file; modpost copies them into the module's __kcrctab.

A module that stands in for a stock vendor module (a stub provider) must export the same CRCs
that the stock importers recorded, or the kernel refuses the importers with
"disagrees about version of symbol".  The natural CRC only matches if every type reachable
from the prototype is spelled exactly like in the vendor tree (member names included), which is
impossible for vendor-private structures.  This tool therefore replaces the CRC of every export
that the stock ABI knows as a *module* export (never an Image export) with the stock value and
prints natural vs stock, so that the log shows which prototypes matched on their own.

  crc_override.py --symvers STOCK_Module.symvers --dir BUILD_DIR

Exit status 0 if something was changed or nothing needed changing, 1 on error.
"""
import argparse
import glob
import os
import re
import sys


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symvers", required=True)
    ap.add_argument("--dir", required=True)
    a = ap.parse_args()

    stock = {}
    for line in open(a.symvers):
        f = line.rstrip("\n").split("\t")
        if len(f) >= 3 and f[0].startswith("0x"):
            stock[f[1]] = (int(f[0], 16), f[2])

    rx = re.compile(r"^#SYMVER (\S+) (0x[0-9a-fA-F]+)$", re.M)
    changed = matched = 0
    for cmd in sorted(glob.glob(os.path.join(a.dir, "**", ".*.o.cmd"), recursive=True)):
        text = open(cmd).read()
        out = text

        def repl(m):
            nonlocal changed, matched
            name, crc = m.group(1), int(m.group(2), 16)
            if name not in stock:
                print("  %-36s natural 0x%08x  (not a stock export: kept)" % (name, crc))
                return m.group(0)
            want, owner = stock[name]
            if owner == "vmlinux":
                sys.exit("crc_override: %s is an Image export; a module must not export it" % name)
            if crc == want:
                matched += 1
                print("  %-36s natural 0x%08x == stock 0x%08x (%s)  natural CRC matches" % (
                    name, crc, want, owner))
                return m.group(0)
            changed += 1
            print("  %-36s natural 0x%08x != stock 0x%08x (%s)  -> stock CRC" % (name, crc, want, owner))
            return "#SYMVER %s 0x%08x" % (name, want)

        out = rx.sub(repl, text)
        if out != text:
            with open(cmd, "w") as fh:
                fh.write(out)
    print("crc_override: %d CRC(s) replaced, %d matched naturally" % (changed, matched))


if __name__ == "__main__":
    main()
