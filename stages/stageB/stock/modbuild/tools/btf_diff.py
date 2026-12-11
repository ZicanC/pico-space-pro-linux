#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""Compare type layouts between two raw BTF blobs.

  btf_diff.py STOCK.btf OURS.btf [--show NAME ...] [--only NAME ...] [--report FILE]
                                  [--known FILE] [--strict]

--strict makes the exit status 2 when any type differs (types listed in the --known file are
reported too: a module that uses a type known to differ is not ABI-safe either).

STOCK.btf is the BTF embedded in the stock kernel Image (ground truth for struct layouts of
the running kernel).  OURS.btf is BTF generated (pahole -J) from an object built in our
ACK-based module build environment.  Every named struct/union/enum/typedef present in both
is compared: size, and for each member its name, bit offset, bitfield width and type.
Member types are compared by name for named aggregates (those are compared on their own)
and structurally for everything else.

Other sub-commands (first argument):
  btf_diff.py --dump FILE.btf NAME...        print the layout of the named types
  btf_diff.py --offsetof FILE.btf STRUCT.member ...
"""
import struct
import sys

KINDS = ["void", "int", "ptr", "array", "struct", "union", "enum", "fwd", "typedef", "volatile",
         "const", "restrict", "func", "func_proto", "var", "datasec", "float", "decl_tag",
         "type_tag", "enum64"]
K = {n: i for i, n in enumerate(KINDS)}


class BTF:
    def __init__(self, path):
        d = open(path, "rb").read()
        magic, ver, flags, hdr_len, type_off, type_len, str_off, str_len = struct.unpack_from("<HBBIIIII", d, 0)
        if magic != 0xeb9f:
            raise SystemExit("%s: not raw BTF" % path)
        self.strs = d[hdr_len + str_off:hdr_len + str_off + str_len]
        self.types = [None]            # id 0 = void
        p = hdr_len + type_off
        end = p + type_len
        while p < end:
            name_off, info, size_type = struct.unpack_from("<III", d, p)
            p += 12
            kind = (info >> 24) & 0x1f
            vlen = info & 0xffff
            kflag = info >> 31
            t = dict(kind=kind, name=self.s(name_off), kflag=kflag, vlen=vlen, st=size_type)
            if kind == K["int"]:
                t["int"], = struct.unpack_from("<I", d, p)
                p += 4
            elif kind == K["array"]:
                t["elem"], t["index"], t["nelems"] = struct.unpack_from("<III", d, p)
                p += 12
            elif kind in (K["struct"], K["union"]):
                mem = []
                for _ in range(vlen):
                    n, ty, off = struct.unpack_from("<III", d, p)
                    p += 12
                    if kflag:
                        mem.append((self.s(n), ty, off & 0xffffff, off >> 24))
                    else:
                        mem.append((self.s(n), ty, off, 0))
                t["members"] = mem
            elif kind == K["enum"]:
                vals = []
                for _ in range(vlen):
                    n, v = struct.unpack_from("<Ii", d, p)
                    p += 8
                    vals.append((self.s(n), v))
                t["values"] = vals
            elif kind == K["enum64"]:
                vals = []
                for _ in range(vlen):
                    n, lo, hi = struct.unpack_from("<III", d, p)
                    p += 12
                    vals.append((self.s(n), (hi << 32) | lo))
                t["values"] = vals
            elif kind == K["func_proto"]:
                params = []
                for _ in range(vlen):
                    n, ty = struct.unpack_from("<II", d, p)
                    p += 8
                    params.append((self.s(n), ty))
                t["params"] = params
            elif kind == K["var"]:
                p += 4
            elif kind == K["datasec"]:
                p += 12 * vlen
            elif kind == K["decl_tag"]:
                p += 4
            self.types.append(t)
        self.by_name = {}
        for i, t in enumerate(self.types):
            if t and t["name"] and t["kind"] in (K["struct"], K["union"], K["enum"], K["enum64"],
                                                  K["typedef"], K["func"]):
                self.by_name.setdefault((self.cls(t), t["name"]), []).append(i)

    def s(self, off):
        end = self.strs.find(b"\0", off)
        return self.strs[off:end].decode(errors="replace")

    @staticmethod
    def cls(t):
        k = t["kind"]
        if k in (K["enum"], K["enum64"]):
            return "enum"
        return KINDS[k]

    # -- structural description of a type reference (named aggregates by name only)
    def ref(self, tid, depth=0):
        if tid == 0:
            return "void"
        t = self.types[tid]
        k = t["kind"]
        if depth > 12:
            return "..."
        if k == K["int"]:
            return "%s:%d" % (t["name"], t["st"])
        if k == K["float"]:
            return "%s:%d" % (t["name"], t["st"])
        if k == K["ptr"]:
            return "*" + self.ref(t["st"], depth + 1)
        if k == K["array"]:
            return "[%d]%s" % (t["nelems"], self.ref(t["elem"], depth + 1))
        if k in (K["struct"], K["union"]):
            if t["name"]:
                return "%s %s" % (KINDS[k], t["name"])
            return self.body(tid, depth + 1)
        if k in (K["enum"], K["enum64"]):
            if t["name"]:
                return "enum %s" % t["name"]
            return "enum{%s}:%d" % (",".join("%s=%d" % v for v in t["values"]), t["st"])
        if k == K["fwd"]:
            return "%s %s" % ("union" if t["kflag"] else "struct", t["name"])
        if k == K["typedef"]:
            return "typedef %s" % t["name"]
        if k in (K["volatile"], K["const"], K["restrict"]):
            # qualifiers do not affect the ABI
            return self.ref(t["st"], depth)
        if k == K["type_tag"]:
            return self.ref(t["st"], depth)
        if k == K["func_proto"]:
            return "fn(%s)->%s" % (",".join(self.ref(p[1], depth + 1) for p in t["params"]),
                                   self.ref(t["st"], depth + 1))
        if k == K["func"]:
            return "func %s" % t["name"]
        return KINDS[k]

    def kabi_slot(self, ty):
        """ANDROID_KABI_USE()/ANDROID_BACKPORT_USE() turn a reserved u64 slot into an anonymous
        union { new member(s); struct { u64 __kabi_reservedN; }; union {}; }.  A used slot is
        layout-compatible with the unused one: return the reserved member's name, else None."""
        t = self.types[ty] if ty else None
        if not t or t["kind"] != K["union"] or t["name"]:
            return None
        for (n, mty, off, bits) in t["members"]:
            mt = self.types[mty] if mty else None
            if (not n and mt and mt["kind"] == K["struct"] and not mt["name"]
                    and len(mt["members"]) == 1
                    and mt["members"][0][0].startswith(("__kabi_reserved", "android_"))):
                return mt["members"][0]
        return None

    def norm_members(self, tid):
        """Members with used KABI slots folded back to the reserved member."""
        out = []
        for (n, ty, off, bits) in self.types[tid]["members"]:
            slot = None if n else self.kabi_slot(ty)
            if slot:
                out.append((slot[0], slot[1], off, 0))
            else:
                out.append((n, ty, off, bits))
        return out

    def size_of(self, tid):
        if tid == 0:
            return 0
        t = self.types[tid]
        k = t["kind"]
        if k in (K["int"], K["float"], K["struct"], K["union"], K["enum"], K["enum64"]):
            return t["st"]
        if k == K["ptr"]:
            return 8
        if k == K["array"]:
            return t["nelems"] * self.size_of(t["elem"])
        if k in (K["typedef"], K["volatile"], K["const"], K["restrict"], K["type_tag"]):
            return self.size_of(t["st"])
        return 0

    def body(self, tid, depth=0, skip=None):
        t = self.types[tid]
        parts = ["%s@%d%s=%s" % (n, off, (":%d" % bits) if bits else "", self.ref(ty, depth + 1))
                 for (n, ty, off, bits) in self.norm_members(tid)
                 if not (skip and skip(n, ty, off, bits))]
        return "%s{size=%d;%s}" % (KINDS[t["kind"]], t["st"], ";".join(parts))

    def describe(self, tid):
        t = self.types[tid]
        k = t["kind"]
        if k in (K["struct"], K["union"]):
            return self.body(tid)
        if k in (K["enum"], K["enum64"]):
            return "enum{%s}:%d" % (",".join("%s=%d" % v for v in t["values"]), t["st"])
        if k == K["typedef"]:
            return "typedef=" + self.ref(t["st"])
        if k == K["func"]:
            return self.ref(t["st"])
        return self.ref(tid)

    def is_fwd_only(self, tid):
        return self.types[tid]["kind"] == K["fwd"]

    def dump(self, tid, out, indent=""):
        t = self.types[tid]
        k = t["kind"]
        if k in (K["struct"], K["union"]):
            out.append("%s%s %s { /* size %d */" % (indent, KINDS[k], t["name"], t["st"]))
            for (n, ty, off, bits) in t["members"]:
                mt = self.types[ty] if ty else None
                loc = "%5d" % (off // 8) if not bits and off % 8 == 0 else "%5d.%d:%d" % (off // 8, off % 8, bits)
                if mt and mt["kind"] in (K["struct"], K["union"]) and not mt["name"]:
                    out.append("%s  /* %s */ %s {" % (indent, loc, KINDS[mt["kind"]]))
                    sub = []
                    self.dump(ty, sub, indent + "    ")
                    out.extend(sub[1:-1])
                    out.append("%s  } %s;" % (indent, n))
                else:
                    out.append("%s  /* %s */ %s %s;" % (indent, loc, self.ref(ty), n))
            out.append("%s};" % indent)
        else:
            out.append("%s%s %s = %s" % (indent, self.cls(t), t["name"], self.describe(tid)))


def member_diff(a, ta, b, tb):
    """Human-readable member level differences between two struct types."""
    out = []
    ma = {m[0]: m for m in a.norm_members(ta) if m[0]}
    mb = {m[0]: m for m in b.norm_members(tb) if m[0]}
    if a.types[ta]["st"] != b.types[tb]["st"]:
        out.append("size stock=%d ours=%d" % (a.types[ta]["st"], b.types[tb]["st"]))
    for n, (_, ty, off, bits) in ma.items():
        if n not in mb:
            out.append("only in stock: %s @%d (%s)" % (n, off // 8, a.ref(ty)))
        else:
            _, ty2, off2, bits2 = mb[n]
            if off != off2 or bits != bits2:
                out.append("moved: %s stock@%d ours@%d" % (n, off // 8, off2 // 8))
            elif a.ref(ty) != b.ref(ty2):
                out.append("type: %s stock=%s ours=%s" % (n, a.ref(ty)[:120], b.ref(ty2)[:120]))
    for n, (_, ty, off, bits) in mb.items():
        if n not in ma:
            out.append("only in ours: %s @%d (%s)" % (n, off // 8, b.ref(ty)))
    return out


PAD_PREFIX = "__stock_compat_pad"


def compare_type(stock, ours, cls, name, tid):
    """Compare our type `tid` (class `cls`, name `name`) with the stock BTF.

    Returns (status, detail).  status is one of
      same       identical layout (used KABI slots count as identical)
      same-pad   identical once our opaque __stock_compat_pad* members are matched against
                 the vendor members they stand in for
      absent     the stock BTF has no type of that name (cannot be checked)
      fwd        ours is only a forward declaration
      collision  both exist but share no member name: unrelated types with the same name
      diff       layouts differ
    """
    t = ours.types[tid]
    if cls == "enum" and not t["values"]:
        return "fwd", ""
    sids = stock.by_name.get((cls, name))
    if not sids:
        return "absent", ""
    d = ours.describe(tid)
    for sid in sids:
        if stock.describe(sid) == d:
            return "same", ""
    if cls in ("struct", "union"):
        pads = [(off, off + ours.size_of(ty) * 8) for (n, ty, off, bits) in t["members"]
                if n.startswith(PAD_PREFIX)]
        if pads:
            def ours_skip(n, ty, off, bits):
                return n.startswith(PAD_PREFIX)
            od = ours.body(tid, skip=ours_skip)
            for sid in sids:
                def stock_skip(n, ty, off, bits, _s=stock):
                    end = off + (bits or _s.size_of(ty) * 8)
                    return any(lo <= off and end <= hi for lo, hi in pads)
                if stock.body(sid, skip=stock_skip) == od:
                    return "same-pad", ""
        best = None
        shared = False
        for sid in sids:
            sn = {m[0] for m in stock.norm_members(sid) if m[0]}
            on = {m[0] for m in ours.norm_members(tid) if m[0]}
            if sn & on or not on or not sn:
                shared = True
            md = member_diff(stock, sid, ours, tid)
            if best is None or len(md) < len(best):
                best = md
        if not shared:
            return "collision", ""
        return "diff", "\n".join("    " + l for l in (best or ["(difference inside an anonymous member)"])[:60])
    if cls == "enum":
        sv = dict(stock.types[sids[0]]["values"])
        ov = dict(t["values"])
        if not set(sv) & set(ov):
            return "collision", ""
        return "diff", "    only in stock %s\n    only in ours %s\n    value changed %s" % (
            [n for n in sv if n not in ov][:40], [n for n in ov if n not in sv][:40],
            [n for n in ov if n in sv and sv[n] != ov[n]][:40])
    return "diff", "    stock=%s\n    ours=%s" % (stock.describe(sids[0])[:200], d[:200])


def load_known(path):
    """Known-difference list: one "<class> <name>" per line, '#' comments."""
    known = set()
    if path:
        for line in open(path):
            line = line.split("#", 1)[0].split()
            if len(line) >= 2:
                known.add((line[0], line[1]))
    return known


def main():
    argv = sys.argv[1:]
    if argv and argv[0] == "--dump":
        b = BTF(argv[1])
        for name in argv[2:]:
            found = False
            for cls in ("struct", "union", "enum", "typedef", "func"):
                for tid in b.by_name.get((cls, name), []):
                    out = []
                    b.dump(tid, out)
                    print("\n".join(out))
                    found = True
            if not found:
                print("%s: not found" % name)
        return 0
    if argv and argv[0] == "--offsetof":
        b = BTF(argv[1])
        for spec in argv[2:]:
            sname, _, member = spec.partition(".")
            for tid in b.by_name.get(("struct", sname), []):
                t = b.types[tid]
                if not member:
                    print("sizeof(struct %s) = %d" % (sname, t["st"]))
                    continue

                def walk(tid, base):
                    for (n, ty, off, bits) in b.types[tid]["members"]:
                        if n == member:
                            return base + off
                        mt = b.types[ty] if ty else None
                        if mt and not n and mt["kind"] in (K["struct"], K["union"]):
                            r = walk(ty, base + off)
                            if r is not None:
                                return r
                    return None
                r = walk(tid, 0)
                print("offsetof(struct %s, %s) = %s" % (sname, member, "?" if r is None else r // 8))
        return 0

    stock_path, ours_path = argv[0], argv[1]
    show, only, report, known_path, strict = [], [], None, None, False
    i = 2
    while i < len(argv):
        if argv[i] == "--show":
            show.append(argv[i + 1]); i += 2
        elif argv[i] == "--only":
            only.append(argv[i + 1]); i += 2
        elif argv[i] == "--report":
            report = argv[i + 1]; i += 2
        elif argv[i] == "--known":
            known_path = argv[i + 1]; i += 2
        elif argv[i] == "--strict":
            strict = True; i += 1
        else:
            raise SystemExit("unknown argument " + argv[i])
    stock, ours = BTF(stock_path), BTF(ours_path)
    known = load_known(known_path)
    lines = []

    def say(s=""):
        lines.append(s)

    say("stock BTF: %d types; ours: %d types" % (len(stock.types) - 1, len(ours.types) - 1))
    stats = {}
    diffs, missing, known_hit = [], [], []
    for (cls, name), ids in sorted(ours.by_name.items()):
        if cls == "func":
            continue
        if only and name not in only:
            continue
        st = stats.setdefault(cls, dict(same=0, pad=0, diff=0, absent=0, other=0))
        for tid in ids:
            status, detail = compare_type(stock, ours, cls, name, tid)
            if status == "same":
                st["same"] += 1
            elif status == "same-pad":
                st["pad"] += 1
            elif status == "absent":
                st["absent"] += 1
                missing.append("%s %s" % (cls, name))
            elif status == "diff":
                if (cls, name) in known:
                    known_hit.append("%s %s" % (cls, name))
                st["diff"] += 1
                diffs.append((cls, name, detail))
            else:
                st["other"] += 1
    for cls, st in sorted(stats.items()):
        say("%-8s identical %5d  identical-with-vendor-padding %3d  DIFFERENT %4d  not in stock BTF %5d  fwd/collision %d" % (
            cls, st["same"], st["pad"], st["diff"], st["absent"], st["other"]))
    say("")
    say("== types whose layout differs (stock vs ours): %d" % len(diffs))
    for cls, name, detail in diffs:
        say("%s %s:%s" % (cls, name, "   [listed in known-differences file]" if (cls, name) in known else ""))
        say(detail)
    for name in show:
        say("")
        for label, b in (("stock", stock), ("ours", ours)):
            for cls in ("struct", "union"):
                for tid in b.by_name.get((cls, name), []):
                    say("-- %s: " % label)
                    out = []
                    b.dump(tid, out)
                    lines.extend(out)
    text = "\n".join(lines) + "\n"
    if report:
        with open(report, "w") as f:
            f.write(text)
        f2 = report + ".absent"
        with open(f2, "w") as f:
            f.write("\n".join(missing) + "\n")
    sys.stdout.write(text)
    if strict and diffs:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
