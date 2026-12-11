#!/usr/bin/env python3
# Compute the git tree object id of the content of a tar(.gz) archive (as produced by
# "git archive" / gitiles "+archive"), without extracting it.  googlesource archives are
# not byte-reproducible, but the tree id is: it must equal the "tree" line of the commit
# the tag points to.  Usage: git_tree_hash.py ARCHIVE [--manifest FILE]
import hashlib
import sys
import tarfile


def obj_id(kind, payload):
    return hashlib.sha1(b"%s %d\0" % (kind, len(payload)) + payload).digest()


class Node:
    __slots__ = ("children",)

    def __init__(self):
        self.children = {}   # name(bytes) -> (mode(bytes), sha(bytes) | Node)


def tree_id(node):
    entries = []
    for name, (mode, val) in node.children.items():
        if isinstance(val, Node):
            if not val.children:      # git does not track empty directories
                continue
            val = tree_id(val)
            sortkey = name + b"/"     # git sorts directories as if they ended in "/"
        else:
            sortkey = name
        entries.append((sortkey, mode, name, val))
    entries.sort(key=lambda e: e[0])
    payload = b"".join(mode + b" " + name + b"\0" + sha for _, mode, name, sha in entries)
    return obj_id(b"tree", payload)


def main():
    archive = sys.argv[1]
    manifest = None
    if len(sys.argv) > 3 and sys.argv[2] == "--manifest":
        manifest = open(sys.argv[3], "w")
    root = Node()
    nfiles = 0
    with tarfile.open(archive, "r:*") as tf:
        for m in tf:
            path = m.name.strip("/")
            if path.startswith("./"):
                path = path[2:]
            if path in ("", ".", "pax_global_header"):
                continue
            parts = path.encode().split(b"/")
            node = root
            for p in parts[:-1]:
                ent = node.children.get(p)
                if ent is None:
                    ent = (b"40000", Node())
                    node.children[p] = ent
                node = ent[1]
            leaf = parts[-1]
            if m.isdir():
                node.children.setdefault(leaf, (b"40000", Node()))
            elif m.issym():
                node.children[leaf] = (b"120000", obj_id(b"blob", m.linkname.encode()))
                nfiles += 1
            elif m.isreg():
                data = tf.extractfile(m).read()
                sha = obj_id(b"blob", data)
                mode = b"100755" if (m.mode & 0o100) else b"100644"
                node.children[leaf] = (mode, sha)
                nfiles += 1
                if manifest:
                    manifest.write("%s  %s\n" % (sha.hex(), path))
            else:
                raise SystemExit("unsupported tar member type: %s" % path)
    print("files=%d tree=%s" % (nfiles, tree_id(root).hex()))


if __name__ == "__main__":
    main()
