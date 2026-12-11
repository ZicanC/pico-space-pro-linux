#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""iatu-compare.py STOCK.transcript OURS.transcript

Compares the inbound iATU programming of two vivian-ep transcripts (v2): the stock copro_pcie
reference (P1-0 baseline) and psl_vivian_pci. For the first programming pass of each run it
extracts, per region 0..8, the ordered BAR0 accesses (R/W, register, value) from the first
LOWER_BASE write on, and compares them with base/limit values symbolised as BARn+offset (BAR2
= base of region 0, BAR4 = base of region 4 of the same run). It also compares the final
window state (the N10 "iatu-ready" snapshot) and lists the regions disabled before
programming (stock: 0..31, clean room: 0..8 by design, docs/p0-dep-copro_pcie.md (C)5).

Accepted access lines: "<seq> A <stream> R|W bar0+0x<off> <size> 0x<val> ... [xN]" (stub era,
raw BAR0 lines) and "... iatu+0x<off> ..." (vivian-dw: offset relative to BAR0+0x5000).
Exit 0 = identical, 1 = difference, 2 = cannot parse.
"""
import re
import sys

LINE = re.compile(r'^\d+ A \S+ ([RW]) (bar0|iatu)\+0x([0-9a-f]+) (\d+) 0x([0-9a-f]+)(.*)$')
REG = {0x00: 'CTRL1', 0x04: 'CTRL2', 0x08: 'LOWER_BASE', 0x0c: 'UPPER_BASE', 0x10: 'LIMIT',
       0x14: 'LOWER_TARGET', 0x18: 'UPPER_TARGET', 0x20: 'UPPER_LIMIT'}
NREF = 9
BAR_OF = [2, 2, 2, 2, 4, 4, 4, 4, 4]


def accesses(path):
    out = []
    with open(path, errors='replace') as f:
        for ln in f:
            m = LINE.match(ln.strip())
            if not m:
                continue
            op, space, off, _size, val, rest = m.groups()
            off = int(off, 16)
            if space == 'iatu':
                off += 0x5000
            if not 0x5100 <= off < 0x9000:
                continue
            rel = off - 0x5100
            region, reg = rel // 0x200, rel % 0x200
            if reg >= 0x100:          # outbound block
                continue
            n = 1
            xm = re.search(r'\sx(\d+)\b', rest)
            if xm:
                n = int(xm.group(1))
            for _ in range(n):
                out.append((op, region, reg, int(val, 16)))
    return out


def first_pass(acc):
    """clear-phase regions, per-region program sequence of the first pass, passes count"""
    try:
        start = next(i for i, a in enumerate(acc) if a[0] == 'W' and a[2] == 0x08)
    except StopIteration:
        return None
    cleared = sorted({a[1] for a in acc[:start] if a[0] == 'W' and a[2] == 0x04})
    seq = {r: [] for r in range(NREF)}
    end = len(acc)
    seen_en8 = False
    for i in range(start, len(acc)):
        op, region, reg, val = acc[i]
        if region < NREF:
            seq[region].append((op, reg, val))
        if region == NREF - 1 and op == 'W' and reg == 0x04 and val & (1 << 31):
            seen_en8 = True
        elif seen_en8 and region == NREF - 1 and op == 'R' and reg == 0x04:
            end = i + 1
            break
    passes = sum(1 for a in acc if a[0] == 'W' and a[1] == 0 and a[2] == 0x08)
    return cleared, seq, passes, acc[start:end]


def window_state(seq):
    st = {}
    for r in range(NREF):
        regs = {}
        for op, reg, val in seq[r]:
            if op == 'W':
                regs[reg] = val
        st[r] = regs
    return st


def bars(st):
    def base(r):
        return (st[r].get(0x0c, 0) << 32) | st[r].get(0x08, 0)
    return {2: base(0), 4: base(4)}


def sym(st, b, r):
    """symbolic base/limit/target of region r"""
    regs = st[r]
    base = (regs.get(0x0c, 0) << 32) | regs.get(0x08, 0)
    hi = regs.get(0x20, 0) if regs.get(0x00, 0) & (1 << 13) else regs.get(0x0c, 0)
    limit = (hi << 32) | regs.get(0x10, 0)
    target = (regs.get(0x18, 0) << 32) | regs.get(0x14, 0)
    bb = b[BAR_OF[r]]
    return ('BAR%d+0x%x' % (BAR_OF[r], base - bb), 'BAR%d+0x%x' % (BAR_OF[r], limit - bb),
            '0x%x' % target, 'ctrl1=0x%x' % regs.get(0x00, 0), 'ctrl2=0x%x' % regs.get(0x04, 0))


def norm_seq(seq, st, b, r):
    """access sequence with base/limit halves replaced by the symbolic window value"""
    s = sym(st, b, r)
    out = []
    for op, reg, val in seq:
        if op == 'W' and reg in (0x08, 0x0c):
            out.append((op, REG[reg], 'base=' + s[0]))
        elif op == 'W' and reg in (0x10, 0x20):
            out.append((op, REG[reg], 'limit=' + s[1]))
        else:
            out.append((op, REG.get(reg, '+0x%x' % reg), '0x%x' % val))
    return out


def main():
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    res = []
    for path in sys.argv[1:]:
        fp = first_pass(accesses(path))
        if fp is None:
            print('cannot find iATU programming in %s' % path)
            return 2
        res.append(fp)
    (c0, s0, p0, _), (c1, s1, p1, _) = res
    st0, st1 = window_state(s0), window_state(s1)
    b0, b1 = bars(st0), bars(st1)
    print('stock  %s: BAR2 bus 0x%x BAR4 bus 0x%x, programming passes %d, regions disabled first: %s'
          % (sys.argv[1], b0[2], b0[4], p0, ','.join(map(str, c0))))
    print('ours   %s: BAR2 bus 0x%x BAR4 bus 0x%x, programming passes %d, regions disabled first: %s'
          % (sys.argv[2], b1[2], b1[4], p1, ','.join(map(str, c1))))
    ok = True
    for r in range(NREF):
        n0, n1 = norm_seq(s0[r], st0, b0, r), norm_seq(s1[r], st1, b1, r)
        same_seq = n0 == n1
        same_state = sym(st0, b0, r) == sym(st1, b1, r)
        ok &= same_seq and same_state
        print('region %d: %s  window %s  sequence %s (%d accesses)'
              % (r, ' '.join(sym(st1, b1, r)), 'same' if same_state else 'DIFFERENT',
                 'same' if same_seq else 'DIFFERENT', len(n1)))
        if not same_seq:
            print('  stock: %s' % n0)
            print('  ours : %s' % n1)
    extra = [r for r in c0 if r not in c1]
    print('info: regions only the stock driver disables before programming: %s (expected, (C)5 / N10)'
          % (','.join(map(str, extra)) or 'none'))
    exp_clear = list(range(NREF))
    if c1 != exp_clear:
        print('clean-room driver disabled %s, expected 0..8' % c1)
        ok = False
    print('IATU-COMPARE: %s (%d/%d windows: same register order and values modulo BAR address)'
          % ('PASS' if ok else 'FAIL', NREF if ok else sum(
              1 for r in range(NREF) if norm_seq(s0[r], st0, b0, r) == norm_seq(s1[r], st1, b1, r)), NREF))
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
