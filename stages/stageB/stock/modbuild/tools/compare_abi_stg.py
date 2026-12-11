#!/usr/bin/env python3
# Compare the symbol CRCs recovered from the stock binaries with the CRCs recorded in the
# ACK ABI definition (gki/aarch64/abi.stg of the source tag).  Equal CRC == gendwarfksyms saw
# the same type graph for that symbol in the stock build and in Google's build of the tag.
# Usage: compare_abi_stg.py ABI_STG STOCK_EXPORTS_TSV STOCK_MODULE_EXPORTS_TSV [OUT_TSV]
import re
import sys


def load_stg(path):
    syms = {}
    cur = None
    with open(path) as f:
        for line in f:
            if line.startswith("elf_symbol {"):
                cur = {}
            elif cur is not None:
                if line.startswith("}"):
                    if "name" in cur:
                        syms[cur["name"]] = cur
                    cur = None
                else:
                    m = re.match(r'\s+(\w+): (.*)', line)
                    if m:
                        cur[m.group(1)] = m.group(2).strip().strip('"')
    return syms


def load_tsv(path):
    out = {}
    with open(path) as f:
        for line in f:
            if line.startswith("#") or not line.strip():
                continue
            c = line.rstrip("\n").split("\t")
            out[c[0]] = c
    return out


def main():
    stg = load_stg(sys.argv[1])
    vm = load_tsv(sys.argv[2])
    mod = load_tsv(sys.argv[3])
    out = open(sys.argv[4], "w") if len(sys.argv) > 4 else None
    with_crc = {n: int(s["crc"], 16) for n, s in stg.items() if "crc" in s}
    print("abi.stg: %d symbols, %d with crc" % (len(stg), len(with_crc)))
    same = diff = 0
    missing = []
    diffs = []
    for name, crc in sorted(with_crc.items()):
        row = vm.get(name) or mod.get(name)
        if row is None:
            missing.append(name)
            continue
        scrc = int(row[1], 16) if row[1] != "-" else None
        if scrc == crc:
            same += 1
            st = "same"
        else:
            diff += 1
            diffs.append(name)
            st = "DIFF"
        if out:
            out.write("%s\t0x%08x\t%s\t%s\t%s\n" % (name, crc, row[1], row[4], st))
    print("compared %d: same CRC %d (%.1f%%), different CRC %d" % (
        same + diff, same, 100.0 * same / max(1, same + diff), diff))
    print("in abi.stg but not exported by the stock Image/modules: %d %s" % (
        len(missing), " ".join(missing[:12])))
    extra = sorted(n for n in vm if n not in stg)
    print("exported by the stock Image but absent from abi.stg of the tag: %d" % len(extra))
    print("  " + " ".join(extra[:400]))
    print("first symbols with a different CRC: " + " ".join(diffs[:60]))


if __name__ == "__main__":
    main()
