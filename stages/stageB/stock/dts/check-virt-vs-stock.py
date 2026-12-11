#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""check-virt-vs-stock.py STOCK.json VIRT.dtb [--md]

Compare the copro nodes of a virt DTB built by make-virt-dtb.sh with the stock nodes
extracted by dtx.py (stock-copro.json) and list every difference:

  same      property identical (after replacing phandles by labels)
  CHANGED   value differs
  DROPPED   stock property missing in the virt tree
  ADDED     property only in the virt tree
  MISSING   stock node not present in the virt tree

Nodes are matched by label, else by path, else by name below the already matched parent.
Exit status: 0 (differences are expected and documented), 2 on usage errors.
"""
import json
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fdtlib import Tree, fmt_value  # noqa: E402

GROUPS = ("P-pcie", "A-core", "B-copro-services")


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    md = "--md" in sys.argv
    if len(args) != 2:
        sys.exit(__doc__)
    stock = json.load(open(args[0]))
    virt = Tree(open(args[1], "rb").read())
    rows, matched = [], {}

    def find_virt(nd):
        if nd["label"] and nd["label"] in virt.sym:
            return virt.find(virt.sym[nd["label"]])
        n = virt.find(nd["path"])
        if n is not None:
            return n
        parent = nd["path"].rsplit("/", 1)[0]
        if parent in matched:
            return matched[parent].child(nd["path"].rsplit("/", 1)[1])
        return None

    nodes = [n for n in stock["nodes"] if n["group"] in GROUPS]
    nodes.sort(key=lambda n: n["path"].count("/"))
    for nd in nodes:
        if nd["group"] == "P-pcie" and nd["compatible"]:
            continue  # the root complex / MSI controller themselves are replaced by the virt host bridge
        vn = find_virt(nd)
        if vn is None:
            rows.append((nd["group"], nd["path"], "-", "MISSING", "", ""))
            continue
        matched[nd["path"]] = vn
        if vn.path != nd["path"]:
            rows.append((nd["group"], nd["path"], "(node path)", "CHANGED", nd["path"], vn.path))
        sprops = {p["name"]: p for p in nd["props"]}
        for name, sp in sprops.items():
            if name not in vn.props:
                rows.append((nd["group"], nd["path"], name, "DROPPED", sp["value"], ""))
                continue
            raw = vn.props[name]
            idx = set(sp["phandle_cells"])
            if idx and (len(raw) % 4 or max(idx) >= len(raw) // 4):
                idx = set()
            if idx:
                cells = struct.unpack(">%dI" % (len(raw) // 4), raw)
                if any(cells[i] not in virt.by_phandle for i in idx):
                    idx = set()
            grp = None
            if name in ("iommu-map", "msi-map") and idx:
                grp = [4] * (len(raw) // 16)
            vval = fmt_value(raw, idx, virt, grp)
            rows.append((nd["group"], nd["path"], name, "same" if vval == sp["value"] else "CHANGED",
                         sp["value"], vval))
        for name in vn.props:
            if name not in sprops and name not in ("phandle", "linux,phandle"):
                rows.append((nd["group"], nd["path"], name, "ADDED", "", fmt_value(vn.props[name])))
    for extra in stock.get("copro_named_props_elsewhere", []):
        if extra["path"] != "/chosen":
            continue
        vn = virt.find(extra["path"])
        have = vn is not None and extra["name"] in vn.props
        vval = fmt_value(vn.props[extra["name"]]) if have else ""
        rows.append(("B-copro-services", extra["path"], extra["name"],
                     "same" if vval == extra["value"] else ("CHANGED" if have else "DROPPED"),
                     extra["value"], vval))

    counts = {}
    for r in rows:
        counts[r[3]] = counts.get(r[3], 0) + 1
    summary = ", ".join("%s=%d" % kv for kv in sorted(counts.items()))
    if md:
        print("| group | stock node | property | result | stock | virt |")
        print("|---|---|---|---|---|---|")
        for g, path, name, st, sv, vv in rows:
            if st == "same":
                continue
            print("| %s | `%s` | `%s` | %s | %s | %s |" % (
                g[0], path, name, st, "`%s`" % sv.replace("|", "\\|") if sv else "",
                "`%s`" % vv.replace("|", "\\|") if vv else ""))
        print()
        print("stock nodes compared: %d; properties: %s" % (len(matched), summary))
    else:
        for g, path, name, st, sv, vv in rows:
            if st != "same":
                print("%-8s %s : %s\n         stock: %s\n         virt:  %s" % (st, path, name, sv, vv))
        print("stock nodes compared: %d; properties: %s" % (len(matched), summary))


if __name__ == "__main__":
    main()
