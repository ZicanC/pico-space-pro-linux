# SPDX-License-Identifier: MIT
"""Minimal flattened-device-tree reader/pretty-printer (pure stdlib).

Used by the stage-B device-tree tooling (dtx.py, dtdiff.py).  It only reads
blobs; nothing here writes a DTB (dtc does that).
"""
import struct
from collections import OrderedDict

FDT_MAGIC = 0xD00DFEED
FDT_BEGIN_NODE, FDT_END_NODE, FDT_PROP, FDT_NOP, FDT_END = 1, 2, 3, 4, 9


class Node:
    __slots__ = ("name", "props", "children", "parent")

    def __init__(self, name, parent=None):
        self.name = name
        self.props = OrderedDict()
        self.children = []
        self.parent = parent

    @property
    def path(self):
        if self.parent is None:
            return "/"
        p = self.parent.path
        return (p if p.endswith("/") else p + "/") + self.name

    def child(self, name):
        for c in self.children:
            if c.name == name:
                return c
        return None

    def walk(self):
        yield self
        for c in self.children:
            yield from c.walk()

    def u32(self, prop, default=None):
        v = self.props.get(prop)
        if v is None or len(v) < 4:
            return default
        return struct.unpack(">I", v[:4])[0]

    def cells(self, prop):
        v = self.props.get(prop, b"")
        return list(struct.unpack(">%dI" % (len(v) // 4), v[: len(v) // 4 * 4]))

    def strings(self, prop):
        v = self.props.get(prop)
        if not v:
            return []
        return [s.decode("utf-8", "replace") for s in v.rstrip(b"\0").split(b"\0")]


class Tree:
    def __init__(self, blob):
        self.root, self.memrsv = parse(blob)
        self.by_phandle = {}
        for n in self.root.walk():
            ph = n.u32("phandle", n.u32("linux,phandle"))
            if ph is not None:
                self.by_phandle[ph] = n
        self.labels = {}  # path -> [labels]
        sym = self.root.child("__symbols__")
        if sym:
            for lbl, raw in sym.props.items():
                p = raw.rstrip(b"\0").decode()
                self.labels.setdefault(p, []).append(lbl)
        self.sym = {l: p for p, ls in self.labels.items() for l in ls}

    def find(self, path):
        if path == "/":
            return self.root
        n = self.root
        for part in path.strip("/").split("/"):
            n = n.child(part)
            if n is None:
                return None
        return n

    def label_of(self, node):
        ls = self.labels.get(node.path)
        return ls[0] if ls else None

    def ref(self, phandle):
        """Human readable reference for a phandle value."""
        n = self.by_phandle.get(phandle)
        if n is None:
            return None
        lbl = self.label_of(n)
        return "&" + lbl if lbl else "&{" + n.path + "}"


def parse(blob):
    (magic, totalsize, off_struct, off_strings, off_rsv, version, _lcv, _cpu,
     size_strings, size_struct) = struct.unpack(">10I", blob[:40])
    if magic != FDT_MAGIC:
        raise ValueError("not a DTB (bad magic)")
    strings = blob[off_strings: off_strings + size_strings]

    def name_at(off):
        end = strings.index(b"\0", off)
        return strings[off:end].decode()

    memrsv = []
    o = off_rsv
    while True:
        a, s = struct.unpack(">QQ", blob[o:o + 16])
        o += 16
        if a == 0 and s == 0:
            break
        memrsv.append((a, s))

    pos = off_struct
    root = None
    cur = None
    while True:
        (tok,) = struct.unpack(">I", blob[pos:pos + 4])
        pos += 4
        if tok == FDT_BEGIN_NODE:
            end = blob.index(b"\0", pos)
            name = blob[pos:end].decode()
            pos = (end + 4) & ~3
            node = Node(name, cur)
            if cur is None:
                root = node
            else:
                cur.children.append(node)
            cur = node
        elif tok == FDT_END_NODE:
            cur = cur.parent
        elif tok == FDT_PROP:
            ln, nameoff = struct.unpack(">II", blob[pos:pos + 8])
            pos += 8
            cur.props[name_at(nameoff)] = blob[pos:pos + ln]
            pos = (pos + ln + 3) & ~3
        elif tok == FDT_NOP:
            continue
        elif tok == FDT_END:
            break
        else:
            raise ValueError("bad FDT token %#x at %#x" % (tok, pos - 4))
    return root, memrsv


# ---------------------------------------------------------------- formatting

def is_strings(v):
    """Stricter than dtc's guess: non-empty printable-ASCII strings only."""
    if not v or v[-1] != 0:
        return False
    parts = v[:-1].split(b"\0")
    for p in parts:
        if not p:
            return False
        if any(c < 0x20 or c > 0x7E for c in p):
            return False
    # a lone 4-byte value such as 0x61626300 is ambiguous; treat >=2 chars as text
    return all(len(p) >= 2 for p in parts) or len(v) % 4 != 0


def fmt_cells(cells, phandle_idx=(), tree=None, group=None):
    """Format u32 cells; cells whose index is in phandle_idx are printed as
    &label.  'group' is an optional list of group lengths."""
    out = []
    for i, c in enumerate(cells):
        if i in phandle_idx and tree is not None:
            r = tree.ref(c)
            out.append(r if r else "0x%x /* dangling phandle */" % c)
        else:
            out.append("0x%x" % c)
    if group:
        res, i = [], 0
        for g in group:
            res.append("<" + " ".join(out[i:i + g]) + ">")
            i += g
        if i < len(out):
            res.append("<" + " ".join(out[i:]) + ">")
        return ", ".join(res)
    # default grouping: a new group starts at every phandle cell
    if phandle_idx:
        res, curg = [], []
        for i, s in enumerate(out):
            if i in phandle_idx and curg:
                res.append("<" + " ".join(curg) + ">")
                curg = []
            curg.append(s)
        if curg:
            res.append("<" + " ".join(curg) + ">")
        return ", ".join(res)
    return "<" + " ".join(out) + ">"


def fmt_value(v, phandle_idx=(), tree=None, group=None):
    if len(v) == 0:
        return ""
    if not phandle_idx and is_strings(v):
        return ", ".join('"%s"' % s.decode() for s in v[:-1].split(b"\0"))
    if len(v) % 4 == 0:
        cells = list(struct.unpack(">%dI" % (len(v) // 4), v))
        return fmt_cells(cells, phandle_idx, tree, group)
    return "[" + " ".join("%02x" % b for b in v) + "]"


def type_of(v, phandle_idx=()):
    if len(v) == 0:
        return "flag"
    if phandle_idx:
        n = len(v) // 4
        if n == len(phandle_idx):
            return "phandle" if n == 1 else "phandle[%d]" % n
        return "phandle+args[%d cells]" % n
    if is_strings(v):
        n = v[:-1].count(b"\0") + 1
        return "string" if n == 1 else "string[%d]" % n
    if len(v) % 4 == 0:
        n = len(v) // 4
        return "u32" if n == 1 else "u32[%d]" % n
    return "bytes[%d]" % len(v)
