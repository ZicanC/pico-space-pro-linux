#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""dtdiff.py A.dtb B.dtb - structural diff of two flattened device trees.

Prints one line per difference:
  +node PATH            node only in B
  -node PATH            node only in A
  +prop PATH:NAME = V   property only in B
  -prop PATH:NAME = V   property only in A
  ~prop PATH:NAME  A -> B
Exit status 0 if identical, 1 if different.
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fdtlib import Tree, fmt_value  # noqa: E402


def short(v, limit=120):
    s = fmt_value(v)
    return s if len(s) <= limit else s[:limit] + " ...(%d bytes)" % len(v)


def index(tree):
    return {n.path: n for n in tree.root.walk()}


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    a, b = (Tree(open(p, "rb").read()) for p in sys.argv[1:3])
    ia, ib = index(a), index(b)
    diff = 0
    for path in sorted(set(ia) | set(ib)):
        if path not in ia:
            # only report the top of an added subtree
            parent = path.rsplit("/", 1)[0] or "/"
            if parent in ia or path == "/":
                n = ib[path]
                cnt = sum(1 for _ in n.walk())
                print("+node %s  (%d node(s); compatible=%s)" % (
                    path, cnt, ",".join(n.strings("compatible")) or "-"))
                for k, v in n.props.items():
                    print("    %s = %s" % (k, short(v)))
            diff = 1
            continue
        if path not in ib:
            parent = path.rsplit("/", 1)[0] or "/"
            if parent in ib or path == "/":
                print("-node %s" % path)
            diff = 1
            continue
        pa, pb = ia[path].props, ib[path].props
        for k in list(pa) + [k for k in pb if k not in pa]:
            if k not in pb:
                print("-prop %s:%s = %s" % (path, k, short(pa[k])))
                diff = 1
            elif k not in pa:
                print("+prop %s:%s = %s" % (path, k, short(pb[k])))
                diff = 1
            elif pa[k] != pb[k]:
                print("~prop %s:%s  %s -> %s" % (path, k, short(pa[k]), short(pb[k])))
                diff = 1
    if a.memrsv != b.memrsv:
        print("~memreserve %r -> %r" % (a.memrsv, b.memrsv))
        diff = 1
    sys.exit(diff)


if __name__ == "__main__":
    main()
