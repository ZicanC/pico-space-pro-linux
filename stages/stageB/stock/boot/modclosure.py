#!/usr/bin/env python3
"""Dependency closure / load order of stock kernel modules, from modinfo "depends=".

Runs inside the stage-B container (needs kmod's modinfo and the read-only
firmware mounts /fw and /fwfs).  It never copies a module: it only prints paths.

    modclosure.py [--order-file OUT] [--tsv] MODULE...

MODULE is a module name ("copro_pcie", "pci-msm-drv": '-' and '_' are equal).
Output order = post-order DFS over depends= (a module comes after everything it
depends on), i.e. a valid insmod order.  Search path: vendor_dlkm first, then
the vendor_boot ramdisk, then system_dlkm (the stock first-stage init loads the
vendor_boot copy, the copies are byte-identical where both exist).
"""
import argparse
import hashlib
import os
import subprocess
import sys

SEARCH = [
    "/fwfs/vendor_dlkm/lib/modules",
    "/fw/boot/vendor_boot/vendor_ramdisk00.d/lib/modules",
    "/fwfs/system_dlkm/lib/modules",
]


def norm(name):
    return name.replace("-", "_")


def build_index():
    idx = {}
    for d in SEARCH:
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            if f.endswith(".ko"):
                idx.setdefault(norm(f[:-3]), []).append(os.path.join(d, f))
    return idx


def modinfo_field(path, field):
    r = subprocess.run(["modinfo", "-F", field, path], capture_output=True, text=True)
    return r.stdout.strip()


def depends(path):
    return [x for x in modinfo_field(path, "depends").split(",") if x]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--order-file", help="write the ordered module paths here (one per line)")
    ap.add_argument("--tsv", action="store_true", help="tab-separated: name, path, size, signed, copies-identical, depends")
    ap.add_argument("modules", nargs="+")
    args = ap.parse_args()

    idx = build_index()
    order, seen, missing = [], set(), []

    def visit(name, chain):
        k = norm(name)
        if k in seen:
            return
        seen.add(k)
        if k not in idx:
            missing.append((name, " <- ".join(chain)))
            return
        for d in depends(idx[k][0]):
            visit(d, (name,) + chain)
        order.append(k)

    for m in args.modules:
        visit(m, ())

    for k in order:
        paths = idx[k]
        p = paths[0]
        # "signed" = a PKCS#7 module signature is appended (modinfo shows sig_id)
        signed = "signed" if modinfo_field(p, "sig_id") else "unsigned"
        same = "-"
        if len(paths) > 1:
            same = "identical" if len({sha256(x) for x in paths}) == 1 else "DIFFERENT"
        if args.tsv:
            print("\t".join([k, p, str(os.path.getsize(p)), signed, same, ",".join(depends(p))]))
        else:
            print(f"{k:24s} {p}  size={os.path.getsize(p)} {signed} copies={len(paths)}({same}) deps={','.join(depends(p)) or '-'}")
    for name, chain in missing:
        print(f"MISSING: no .ko for dependency '{name}' (needed by: {chain})", file=sys.stderr)
    print(f"# {len(order)} modules, {len(missing)} missing", file=sys.stderr)

    if args.order_file:
        with open(args.order_file, "w") as fh:
            for k in order:
                fh.write(idx[k][0] + "\n")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
