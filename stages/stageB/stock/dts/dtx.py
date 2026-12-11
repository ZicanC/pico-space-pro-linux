#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""dtx.py - extract the copro-relevant part of a stock (base + overlay) device tree.

Inputs are read by path at run time (nothing vendor-derived is stored next to
this script).  Outputs go to --out-dir (under out/, never distributed):

  stock-copro-excerpt.dts   cleaned DTS view of the selected nodes (labels instead of phandles)
  stock-copro-props.md      one table row per property: value, type, who references the name
  stock-copro-refs.md       every node referenced by phandle from the selected nodes
  stock-copro.json          the same data, machine readable

Phandle positions are exact for everything that comes from the overlay
(__fixups__/__local_fixups__ of the .dtbo); for properties inherited from the
base DTB they are derived from the usual "<provider> + #xxx-cells" conventions.
"""
import argparse
import json
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fdtlib import Tree, fmt_value, type_of, is_strings  # noqa: E402

NAME_RE = re.compile(r"copro|lite|literpc|litequeue|hmd|bd_event|time_sync|vtty", re.I)
# name hits that are Qualcomm's own and unrelated to the co-processor
FALSE_POS_RE = re.compile(r"ipclite|csid-lite|ife-lite|pmih010x[-_]lite|temp-alarm-lite", re.I)

# property name -> "#xxx-cells" of the provider (base-DTB heuristics only)
CELL_SPECS = {
    "clocks": ("#clock-cells", None),
    "resets": ("#reset-cells", None),
    "interconnects": ("#interconnect-cells", None),
    "power-domains": ("#power-domain-cells", None),
    "iommus": ("#iommu-cells", None),
    "phys": ("#phy-cells", None),
    "mboxes": ("#mbox-cells", None),
    "interrupts-extended": ("#interrupt-cells", None),
    "io-channels": ("#io-channel-cells", None),
    "msi-parent": ("#msi-cells", 0),
    "dmas": ("#dma-cells", None),
}
PLAIN_PHANDLE_PROPS = {"interrupt-parent", "memory-region", "qcom,iommu-group", "extcon",
                       "nvmem-cells", "nvmem", "target"}
MAP_PROPS = {"iommu-map": "#iommu-cells", "msi-map": "#msi-cells"}

# vendor modules that belong to (or sit next to) the co-processor stack
COPRO_SET = re.compile(r"^(copro_|hmd_pm$|bd_event$|time_sync$|trace_console$|pci-msm-drv$|pcie_switch$|"
                       r"pcie-pdc$|lsfpga$|cable_mngr$|vivid|mspidev$)")
# generic properties consumed by the OF core / driver core / subsystems, not by the binding driver
STD_RE = re.compile(r"compatible|reg|reg-names|status|ranges|dma-ranges|device_type|interrupts|"
                    r"interrupt-names|interrupt-parent|#[a-z-]+-cells|bus-range|pinctrl-names|pinctrl-\d+|"
                    r"memory-region|interconnects|interconnect-names|msi-parent|msi-map|iommu-map|iommus|"
                    r"dma-coherent|resets|reset-names|power-domains|power-domain-names|clocks|clock-names|"
                    r"linux,pci-domain|size|alignment|reusable|no-map|alloc-ranges|msi-controller|"
                    r"spi-max-frequency|iommu-addresses|extcon")


def overlay_info(ovl, base):
    """Return (positions, origin): exact phandle byte offsets and the fragment a
    (merged path, property) comes from, replaying fragments in order."""
    fix = {}  # (overlay path, prop) -> set(offsets)
    fx = ovl.root.child("__fixups__")
    targets = {}
    if fx:
        for label, raw in fx.props.items():
            for ent in raw.rstrip(b"\0").split(b"\0"):
                path, prop, off = ent.decode().rsplit(":", 2)
                fix.setdefault((path, prop), set()).add(int(off))
                if prop == "target":
                    targets[path] = base.sym.get(label)
    lf = ovl.root.child("__local_fixups__")
    if lf:
        for n in lf.walk():
            opath = n.path[len("/__local_fixups__"):] or "/"
            for prop, raw in n.props.items():
                offs = struct.unpack(">%dI" % (len(raw) // 4), raw)
                fix.setdefault((opath, prop), set()).update(offs)
    positions, origin = {}, {}
    for frag in ovl.root.children:
        if not frag.name.startswith("fragment"):
            continue
        ov = frag.child("__overlay__")
        if ov is None:
            continue
        if "target-path" in frag.props:
            tpath = frag.strings("target-path")[0]
        else:
            tpath = targets.get(frag.path)
        if tpath is None:
            print("warning: cannot resolve target of", frag.path, file=sys.stderr)
            continue
        for n in ov.walk():
            rest = n.path[len(ov.path):]
            mpath = (tpath.rstrip("/") + rest) or "/"
            for prop in n.props:
                positions[(mpath, prop)] = set(fix.get((n.path, prop), ()))
                origin[(mpath, prop)] = frag.name
            origin.setdefault((mpath, None), frag.name)
    return positions, origin


def guess_phandles(tree, node, prop):
    """Heuristic phandle cell indexes (+ group lengths) for base-DTB properties."""
    raw = node.props[prop]
    if len(raw) % 4 or not raw:
        return set(), None
    cells = node.cells(prop)
    spec = None
    if prop in CELL_SPECS:
        spec = CELL_SPECS[prop]
    elif re.search(r"(^|[-_,])gpios?$", prop):
        spec = ("#gpio-cells", None)
    if spec:
        idx, groups, i = set(), [], 0
        while i < len(cells):
            tgt = tree.by_phandle.get(cells[i])
            if tgt is None:
                return set(), None
            n = tgt.u32(spec[0], spec[1])
            if n is None:
                return set(), None
            idx.add(i)
            groups.append(1 + n)
            i += 1 + n
        return (idx, groups) if i == len(cells) else (set(), None)
    if prop in MAP_PROPS:
        if len(cells) % 4:
            return set(), None
        idx = set(range(1, len(cells), 4))
        if all(cells[i] in tree.by_phandle for i in idx):
            return idx, [4] * (len(cells) // 4)
        return set(), None
    if prop in PLAIN_PHANDLE_PROPS or prop.endswith("-supply") or re.fullmatch(r"pinctrl-\d+", prop):
        if all(c in tree.by_phandle for c in cells):
            return set(range(len(cells))), [1] * len(cells)
    return set(), None


class Extract:
    def __init__(self, merged, ovl, base):
        self.t = merged
        self.positions, self.origin = overlay_info(ovl, base) if ovl else ({}, {})
        self.dangling = 0

    def phandles(self, node, prop):
        """-> (set of cell indexes that are phandles, group lengths or None, exact?)"""
        key = (node.path, prop)
        if key in self.positions:
            idx = {o // 4 for o in self.positions[key]}
            cells = node.cells(prop)
            for i in idx:
                if cells[i] not in self.t.by_phandle:
                    self.dangling += 1
            group = None
            if prop in MAP_PROPS and len(cells) % 4 == 0 and idx == set(range(1, len(cells), 4)):
                group = [4] * (len(cells) // 4)
            return idx, group, True
        idx, group = guess_phandles(self.t, node, prop)
        return idx, group, False

    def value(self, node, prop):
        idx, group, _ = self.phandles(node, prop)
        raw = node.props[prop]
        return fmt_value(raw, idx, self.t, group), type_of(raw, idx)

    def refs(self, node, prop):
        idx, _, _ = self.phandles(node, prop)
        cells = node.cells(prop)
        return [self.t.by_phandle[cells[i]] for i in sorted(idx) if cells[i] in self.t.by_phandle]

    def node_origin(self, node):
        return self.origin.get((node.path, None), "base")

    def prop_origin(self, node, prop):
        return self.origin.get((node.path, prop), "base")


def select_nodes(tree):
    sel, false_pos = [], []
    for n in tree.root.walk():
        if n.path.startswith("/__") or n.path == "/":
            continue
        comp = n.strings("compatible")
        by_comp = any(c.startswith("bytedance,") for c in comp)
        by_name = bool(NAME_RE.search(n.name))
        extra = any(c.startswith(("copro,", "hmd_power_manager")) for c in comp)
        if not (by_comp or by_name or extra):
            continue
        if not by_comp and FALSE_POS_RE.search(n.path):
            false_pos.append(n)
            continue
        sel.append(n)
    return sel, false_pos


def classify(n):
    """Coarse group used for ordering the report."""
    comp = " ".join(n.strings("compatible"))
    p = n.path
    if "/pinctrl@" in p and not comp:
        return "D-pinctrl"
    if "/virtual-sensors/" in p or "/thermal-zones/" in p or "/vadc@" in p:
        return "D-thermal"
    core = ("copro-platform", "copro-virtio", "copro-lite_queue", "copro-ipc", "lite-ipc",
            "copro-pm", "hmd_power_manager")
    if any(c in comp for c in core) or "copro_pci_iommu" in p or p.endswith("/pcie_0x400@0,0") \
            or "copro_mem_region" in p:
        return "A-core"
    if re.search(r"bytedance,(cboot|rmtfs|nv|copro-|virt-tty)|copro,", comp) or "copro" in n.name:
        return "B-copro-services"
    return "C-other-bytedance"


def dts_node(ex, node, depth, out, only_children=None, note=None):
    ind = "\t" * depth
    lbl = ex.t.label_of(node)
    head = (lbl + ": " if lbl else "") + (node.name or "/")
    org = ex.node_origin(node)
    out.append("%s%s {%s" % (ind, head, "\t/* %s%s */" % (org, "; " + note if note else "") if depth == 0 or note else ""))
    for prop in node.props:
        if prop in ("phandle", "linux,phandle"):
            continue
        val, _typ = ex.value(node, prop)
        if len(val) > 400:
            val = val[:200] + " ... /* %d bytes, truncated */" % len(node.props[prop])
        out.append("%s\t%s%s;" % (ind, prop, " = " + val if val else ""))
    for c in node.children:
        if only_children is not None and c not in only_children:
            continue
        out.append("")
        dts_node(ex, c, depth + 1, out)
    out.append("%s};" % ind)


def scan_strings(path):
    with open(path, "rb") as f:
        data = f.read()
    return set(re.findall(rb"[\x20-\x7e]{2,}(?=\x00)", data))


def load_modules(dirs, kernel, extra_bins):
    mods = {}
    for d in dirs:
        for root, _dirs, files in os.walk(d):
            for fn in files:
                if fn.endswith(".ko"):
                    name = fn[:-3]
                    if name in mods:
                        continue
                    try:
                        mods[name] = scan_strings(os.path.join(root, fn))
                    except OSError as e:
                        print("warning:", e, file=sys.stderr)
    kern = scan_strings(kernel) if kernel else set()
    bins = {os.path.basename(p): scan_strings(p) for p in extra_bins if os.path.exists(p)}
    return mods, kern, bins


def md_escape(s):
    return s.replace("|", "\\|")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--merged", required=True)
    ap.add_argument("--overlay")
    ap.add_argument("--base")
    ap.add_argument("--modules-dir", action="append", default=[])
    ap.add_argument("--kernel")
    ap.add_argument("--userspace-bin", action="append", default=[])
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--pcie-label", default="pcie")
    ap.add_argument("--ep-label", default="copro_pci")
    a = ap.parse_args()

    merged = Tree(open(a.merged, "rb").read())
    ovl = Tree(open(a.overlay, "rb").read()) if a.overlay else None
    base = Tree(open(a.base, "rb").read()) if a.base else None
    ex = Extract(merged, ovl, base)
    os.makedirs(a.out_dir, exist_ok=True)

    sel, false_pos = select_nodes(merged)
    # the PCIe root complex and the chain down to the endpoint node
    pcie = merged.find(merged.sym[a.pcie_label])
    ep = merged.find(merged.sym[a.ep_label])
    chain = []
    n = ep
    while n is not None and n is not pcie:
        chain.append(n)
        n = n.parent
    chain.reverse()
    extra = [pcie] + chain
    msi = merged.sym.get("pcie_snps_msi")
    if msi:
        extra.append(merged.find(msi))
    allsel = []
    forced_group = {}
    for n in extra + sel:
        if n not in allsel:
            allsel.append(n)
    # descendants of selected copro nodes belong to the same binding (e.g. the thermal array)
    for n in list(sel):
        g = classify(n)
        if g[0] in "AB":
            for d in n.walk():
                if d not in allsel:
                    allsel.append(d)
                    forced_group[d.path] = g

    mods, kern, bins = load_modules(a.modules_dir, a.kernel, a.userspace_bin)

    def readers(s):
        b = s.encode()
        return sorted(m for m, ss in mods.items() if b in ss)

    # ---------------------------------------------------------------- JSON + tables
    data = {"merged": os.path.basename(a.merged), "nodes": [], "refs": [], "false_positives":
            [n.path for n in false_pos]}
    ref_nodes = {}
    rows = []
    for n in allsel:
        comp = n.strings("compatible")
        binders = sorted({m for c in comp for m in readers(c)})
        nd = {"path": n.path, "label": merged.label_of(n),
              "group": "P-pcie" if n in extra else forced_group.get(n.path) or classify(n),
              "origin": ex.node_origin(n), "compatible": comp, "binding_modules": binders, "props": []}
        for prop, raw in n.props.items():
            if prop in ("phandle", "linux,phandle"):
                continue
            val, typ = ex.value(n, prop)
            idx, _g, exact = ex.phandles(n, prop)
            for r in ex.refs(n, prop):
                ref_nodes.setdefault(r.path, {"node": r, "by": []})["by"].append((n.path, prop))
            rd = readers(prop)
            vals = []
            if is_strings(raw) and not idx:
                for s in n.strings(prop):
                    vr = readers(s)
                    if vr:
                        vals.append({"value": s, "modules": vr})
            # gpiod_get(dev, "foo") / regulator_get(dev, "foo") look up "foo-gpio(s)" / "foo-supply"
            conid, conid_mods = None, []
            mm = re.fullmatch(r"(.+)-(gpios?|supply)", prop)
            if mm:
                conid = mm.group(1)
                conid_mods = [m for m in readers(conid) if m in binders or COPRO_SET.match(m)]
            nd["props"].append({
                "name": prop, "value": val, "type": typ, "origin": ex.prop_origin(n, prop),
                "phandle_exact": exact if idx else None,
                "phandle_cells": sorted(idx),
                "standard": bool(STD_RE.fullmatch(prop)),
                "name_in_binding_modules": [m for m in rd if m in binders],
                "name_in_modules": rd, "name_in_kernel": prop.encode() in kern,
                "name_in_userspace": sorted(b for b, ss in bins.items() if prop.encode() in ss),
                "con_id": conid, "con_id_in_modules": conid_mods,
                "value_strings_in_modules": vals,
            })
        data["nodes"].append(nd)

    data["copro_named_props_elsewhere"] = []
    selpaths = {n.path for n in allsel}
    for n in merged.root.walk():
        if n.path.startswith("/__") or n.path in selpaths:
            continue
        for prop in n.props:
            if re.search(r"copro|vivian|vtty|lite_?queue|literpc|time_sync|bd_event", prop, re.I):
                val, typ = ex.value(n, prop)
                data["copro_named_props_elsewhere"].append(
                    {"path": n.path, "name": prop, "value": val, "type": typ,
                     "origin": ex.prop_origin(n, prop), "name_in_modules": readers(prop),
                     "name_in_userspace": sorted(b for b, ss in bins.items() if prop.encode() in ss)})

    kinds = (("gpio-controller", "gpio"), ("#clock-cells", "clock"), ("#interconnect-cells", "interconnect"),
             ("#iommu-cells", "iommu"), ("regulator-name", "regulator"), ("msi-controller", "msi"),
             ("interrupt-controller", "irqchip"))
    for path, r in sorted(ref_nodes.items()):
        n = r["node"]
        kind = [k for p, k in kinds if p in n.props]
        if path.startswith("/reserved-memory/"):
            kind.append("reserved-memory")
        if not kind and ("pins" in n.props or any("pins" in c.props for c in n.children)):
            kind.append("pinctrl-state")
        if not kind and "qcom,rpmh" in " ".join(n.parent.strings("compatible") if n.parent else []):
            kind.append("regulator")
        cells = {p: n.u32(p) for p in n.props if p.startswith("#") and p.endswith("-cells")}
        pins = []
        for c in [n] + n.children:
            if "pins" in c.props:
                pins.append({k: (c.strings(k) if is_strings(c.props[k]) else
                                 (c.cells(k) if c.props[k] else True))
                             for k in c.props if k not in ("phandle",)})
        data["refs"].append({"path": path, "label": merged.label_of(n), "kind": kind or ["other"],
                             "compatible": n.strings("compatible"), "cells": cells,
                             "status": n.strings("status"), "pins": pins,
                             "referenced_by": sorted(set("%s:%s" % x for x in r["by"]))})

    # ---------------------------------------------------------------- DTS excerpt
    out = ["/* generated by dtx.py from %s (+ %s); hardware description only */" %
           (os.path.basename(a.base or "?"), os.path.basename(a.overlay or "?")), ""]
    done = set()
    order = {"P-pcie": 0, "A-core": 1, "B-copro-services": 2, "C-other-bytedance": 3, "D-thermal": 4, "D-pinctrl": 5}
    # PCIe RC with only the chain towards the endpoint
    dts_pcie = []
    def emit_chain(node, depth):
        ind = "\t" * depth
        lbl = merged.label_of(node)
        dts_pcie.append("%s%s%s {" % (ind, lbl + ": " if lbl else "", node.name))
        for prop in node.props:
            if prop == "phandle":
                continue
            val, _ = ex.value(node, prop)
            if len(val) > 300:
                val = val[:160] + " ... /* %d bytes */" % len(node.props[prop])
            dts_pcie.append("%s\t%s%s;\t/* %s */" % (ind, prop, " = " + val if val else "", ex.prop_origin(node, prop)))
        for c in node.children:
            if c in chain or c.parent is ep or (c.parent in chain and c in chain):
                dts_pcie.append("")
                emit_chain(c, depth + 1)
            else:
                dts_pcie.append("%s\t/* sibling %s omitted */" % (ind, c.name))
        dts_pcie.append("%s};" % ind)
        done.add(node)
        for c in node.children:
            done.add(c)
    emit_chain(pcie, 0)
    out += ["/* ---- PCIe root complex and the path to the Vivian endpoint ---- */"] + dts_pcie + [""]
    for n in sorted([x for x in allsel if x not in done and x.parent not in allsel],
                    key=lambda x: (order.get(forced_group.get(x.path) or classify(x), 9), x.path)):
        # skip nodes whose ancestor is already printed
        anc = n.parent
        skip = False
        while anc is not None:
            if anc in allsel and anc not in extra:
                skip = True
            anc = anc.parent
        if skip:
            continue
        out.append("/* %s  [%s] */" % (n.parent.path if n.parent else "/", classify(n)))
        dts_node(ex, n, 0, out)
        out.append("")
    with open(os.path.join(a.out_dir, "stock-copro-excerpt.dts"), "w") as f:
        f.write("\n".join(out) + "\n")

    # ---------------------------------------------------------------- property table
    def who(nd, p):
        """Compact evidence code for 'which code references this property name'."""
        binders = nd["binding_modules"]
        out = []
        if p["name_in_binding_modules"]:
            out.append("drv:" + ",".join(p["name_in_binding_modules"]))
        if p["con_id_in_modules"]:
            out.append('conid("%s"):%s' % (p["con_id"], ",".join(p["con_id_in_modules"])))
        cop = [m for m in p["name_in_modules"] if m not in binders and COPRO_SET.match(m)]
        rest = [m for m in p["name_in_modules"] if m not in binders and not COPRO_SET.match(m)]
        if p["standard"]:
            out.append("core" if p["name_in_kernel"] else "std(not in Image)")
        else:
            if cop:
                out.append("mod:" + ",".join(cop))
            if p["name_in_kernel"]:
                out.append("Image")
            if rest and not (p["name_in_binding_modules"] or p["con_id_in_modules"] or cop):
                out.append("other(%d):%s" % (len(rest), ",".join(rest[:3])))
        if p["name_in_userspace"]:
            out.append("user:" + ",".join(p["name_in_userspace"]))
        # string values: which module holds the same string (names lists: also say when nobody does)
        vals = []
        if p["name"] not in ("compatible", "status", "device_type") and p["type"].startswith("string"):
            found = {v["value"]: v["modules"] for v in p["value_strings_in_modules"]}
            for sval in p["value"].strip('"').split('", "'):
                mods_ = found.get(sval, [])
                vm = [m for m in mods_ if (m in binders if binders else COPRO_SET.match(m))]
                if vm:
                    vals.append('"%s"@%s' % (sval, ",".join(vm)))
                elif p["name"].endswith("-names") and binders:
                    vals.append('"%s"@none' % sval)
        if vals:
            out.append("val:" + " ".join(vals))
        unread = not (p["name_in_binding_modules"] or p["con_id_in_modules"] or cop or p["standard"]
                      or p["name_in_userspace"])
        if unread:
            out.insert(0, "UNREAD")
        return "; ".join(out), unread

    md = []
    for nd in sorted(data["nodes"], key=lambda d: (order.get(d["group"], 9), d["path"])):
        md.append("#### `%s`%s" % (nd["path"], " (`%s`)" % nd["label"] if nd["label"] else ""))
        md.append("")
        md.append("group %s; origin %s; compatible %s; module(s) holding the compatible string: %s" % (
            nd["group"], nd["origin"], ", ".join("`%s`" % c for c in nd["compatible"]) or "-",
            ", ".join(nd["binding_modules"]) or "none"))
        md.append("")
        md.append("| property | value | type | origin | referenced by |")
        md.append("|---|---|---|---|---|")
        for p in nd["props"]:
            val = p["value"]
            if len(val) > 160:
                val = val[:150] + " ..."
            w, unread = who(nd, p)
            p["who"] = w
            p["unread"] = unread
            md.append("| `%s` | %s | %s | %s | %s |" % (p["name"], "`%s`" % md_escape(val) if val else "", p["type"],
                                                    p["origin"], md_escape(w)))
        md.append("")
    with open(os.path.join(a.out_dir, "stock-copro-props.md"), "w") as f:
        f.write("\n".join(md) + "\n")
    with open(os.path.join(a.out_dir, "stock-copro.json"), "w") as f:
        json.dump(data, f, indent=1)

    md = ["| label | path | kind | compatible | #cells | status | referenced by |", "|---|---|---|---|---|---|---|"]
    for r in data["refs"]:
        by = r["referenced_by"]
        md.append("| %s | `%s` | %s | %s | %s | %s | %s |" % (
            "`%s`" % r["label"] if r["label"] else "-", r["path"], ",".join(r["kind"]),
            ", ".join(r["compatible"]) or "-",
            ", ".join("%s=%s" % kv for kv in r["cells"].items()) or "-",
            ",".join(r["status"]) or "-",
            "; ".join(by[:4]) + (" +%d" % (len(by) - 4) if len(by) > 4 else "")))
    with open(os.path.join(a.out_dir, "stock-copro-refs.md"), "w") as f:
        f.write("\n".join(md) + "\n")

    print("selected nodes: %d (+%d pcie chain), false positives skipped: %d, referenced nodes: %d, "
          "dangling exact phandles: %d, modules scanned: %d" %
          (len(sel), len(extra), len(false_pos), len(ref_nodes), ex.dangling, len(mods)))


if __name__ == "__main__":
    main()
