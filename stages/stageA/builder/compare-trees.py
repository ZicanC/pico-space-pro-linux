#!/usr/bin/env python3
"""Compare two build output trees (M5.8: Docker build vs Builder VM build).

    compare-trees.py <A> <B> [--show N] [--config]

Prints: files only in A / only in B, how many files are byte-identical, the differing files
(size and sha256 prefix on both sides), symlinks that differ, and for kernel configs (files
named config, config-*, .config) the CONFIG_ lines that differ (--config). Exit status 0 when
the trees are identical, 1 otherwise. Standard library only; runs on macOS and Linux.
"""
import hashlib
import os
import sys


def walk(root):
    out = {}
    for d, dirs, files in os.walk(root):
        dirs.sort()
        for n in sorted(files + [x for x in dirs if os.path.islink(os.path.join(d, x))]):
            p = os.path.join(d, n)
            rel = os.path.relpath(p, root)
            if os.path.islink(p):
                out[rel] = ("link", os.readlink(p), 0)
            elif os.path.isfile(p):
                h = hashlib.sha256()
                with open(p, "rb") as f:
                    for b in iter(lambda: f.read(1 << 20), b""):
                        h.update(b)
                out[rel] = ("file", h.hexdigest(), os.path.getsize(p))
    return out


def config_lines(path):
    d = {}
    with open(path, errors="replace") as f:
        for line in f:
            line = line.rstrip("\n")
            if line.startswith("CONFIG_"):
                k, _, v = line.partition("=")
                d[k] = v
            elif line.startswith("# CONFIG_") and line.endswith(" is not set"):
                d[line.split()[1]] = "n"
    return d


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    show = 40
    if "--show" in argv:
        show = int(argv[argv.index("--show") + 1])
        args.remove(str(show))
    if len(args) != 2:
        print(__doc__.strip())
        return 2
    a, b = args
    ta, tb = walk(a), walk(b)
    only_a = sorted(set(ta) - set(tb))
    only_b = sorted(set(tb) - set(ta))
    both = sorted(set(ta) & set(tb))
    same = [p for p in both if ta[p] == tb[p]]
    diff = [p for p in both if ta[p] != tb[p]]
    print("A: %s (%d entries)\nB: %s (%d entries)" % (a, len(ta), b, len(tb)))
    print("identical: %d, different: %d, only in A: %d, only in B: %d" % (len(same), len(diff), len(only_a), len(only_b)))
    for title, items in (("only in A", only_a), ("only in B", only_b)):
        if items:
            print("== %s" % title)
            for p in items[:show]:
                print("   " + p)
            if len(items) > show:
                print("   … %d more" % (len(items) - show))
    if diff:
        print("== different")
        for p in diff[:show]:
            ka, va, sa = ta[p]
            kb, vb, sb = tb[p]
            if ka == "link" or kb == "link":
                print("   %-60s %s -> %s | %s -> %s" % (p, ka, va, kb, vb))
            else:
                print("   %-60s %10d %s | %10d %s" % (p, sa, va[:12], sb, vb[:12]))
        if len(diff) > show:
            print("   … %d more" % (len(diff) - show))
    if "--config" in argv:
        for p in diff:
            n = os.path.basename(p)
            if n in ("config", ".config") or n.startswith("config-"):
                ca, cb = config_lines(os.path.join(a, p)), config_lines(os.path.join(b, p))
                keys = sorted(k for k in set(ca) | set(cb) if ca.get(k) != cb.get(k))
                print("== %s: %d CONFIG_ symbols differ" % (p, len(keys)))
                for k in keys[:show]:
                    print("   %-40s %s | %s" % (k, ca.get(k, "<absent>"), cb.get(k, "<absent>")))
    return 0 if not (diff or only_a or only_b) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
