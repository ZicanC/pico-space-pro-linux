#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""dtx-compare.py REF.json OTHER.json... - compare the copro node sets produced by dtx.py.

Reports, per OTHER file, nodes/properties that differ from REF (rendered values, i.e.
phandles already replaced by labels, so pure phandle renumbering does not show up).
"""
import json
import sys


def load(p):
    d = json.load(open(p))
    return {n["path"]: {q["name"]: q["value"] for q in n["props"]} for n in d["nodes"]}, d


def main():
    ref, _ = load(sys.argv[1])
    for p in sys.argv[2:]:
        oth, d = load(p)
        out = []
        for path in sorted(set(ref) | set(oth)):
            if path not in oth:
                out.append("  -node %s" % path)
            elif path not in ref:
                out.append("  +node %s" % path)
            else:
                a, b = ref[path], oth[path]
                for k in sorted(set(a) | set(b)):
                    if a.get(k) != b.get(k):
                        out.append("  ~ %s : %s\n      ref:   %s\n      other: %s" % (
                            path, k, str(a.get(k, "(absent)"))[:300], str(b.get(k, "(absent)"))[:300]))
        print("== %s vs ref: %s" % (d["merged"], "identical" if not out else "%d difference(s)" % len(out)))
        print("\n".join(out))


if __name__ == "__main__":
    main()
