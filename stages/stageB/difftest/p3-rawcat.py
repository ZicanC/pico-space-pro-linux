#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
p3-rawcat.py - classify the RAW (non-semantic) differences between two vivian-ep transcripts
by category, with counts (docs/p3-diff.md section 6). Owner: p3-ab.

  p3-rawcat.py [--no-cut] [--examples N] A.transcript B.transcript

Input normalisation is exactly tdiff --raw (device-spec 14.3 N1 seq, N2 time, N7 cfg drop,
N17 cut): qemu/test/tnorm.py normalize(mode='raw'). The two record sequences are aligned with
difflib (same as tdiff --raw); every record outside an 'equal' block is a raw difference and is
put into the first matching category below. Within a category the changed records are split:
  moved      the same record text is changed on both sides (only its position differs)
  seqno      rpmsg records that become equal when the LiteRPC seqno byte (data= byte 0) and the
             sha= over it are masked (N14 / N5 material)
  addr       register writes that become equal when a raw value the model symbolised as an AP
             DMA address ('<hex> ... val=ap:...', N3) is masked (allocation artefact)
  a-only     remaining records only on side a (count) ...
  b-only     ... and only on side b
Exit: 0 raw sequences identical, 1 different, 2 error.
"""
import argparse
import difflib
import os
import re
import sys
from collections import Counter, OrderedDict

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'qemu', 'test'))
import tnorm  # noqa: E402

# (category, regex over 'cls stream rest', short description); first match wins
CATS = [
    ('iatu-clear-loop', r'^A (iatu \S+ iatu\+\S+ \d+ \S+ sym=ib(9|1\d|2\d|3[01])\.CTRL2|ipc\.d4c\d+ \S+ mbx\+\S+ \d+ \S+ sym=c\d+\.DSET)',
     'stock copro_pcie clears CTRL2 of 32 inbound regions; regions 9-23 are unused iATU slots, '
     '24-31 alias PCIe_MAILBOX cN.DSET (store-only); B1 touches only the 9 windows'),
    ('iatu-access', r'^A iatu ', 'iATU register access order / read-backs of the 9 windows'),
    ('rsc-read', r'^A rsc R ', 'resource-table reads (polling / field reads)'),
    ('rsc-write', r'^A rsc W ', 'resource-table writes'),
    ('mbox-access', r'^A (ipc|plc)\S* ', 'mailbox SEND / DR register accesses'),
    ('other-access', r'^A ', 'other register accesses'),
    ('msi-mask', r'^S pci\.mask msi-mask ', 'per-vector MSI mask/unmask order'),
    ('msi', r'^D pci msi ', 'MSI deliveries'),
    ('ipc-ack', r'ipc-ack', 'register-mode acknowledgements (SEND=2)'),
    ('lipc-msg', r'^S lipc\.', 'lite_ipc messages (mode=reg/mem and position)'),
    ('hs', r'^S hs ', 'memory-mode handshake states'),
    ('lq', r'^S lq ', 'LiteQueue service events'),
    ('rpmsg', r'^S rpmsg\.', 'rpmsg / LiteRPC messages'),
    ('virtio-ring', r'^[SD] (vq\d|ipc\.d[24]c0) (kick|notify|vq-used|ipc-tx|ipc-rx)\b',
     'virtio kicks / notifications / used entries'),
    ('rsc-event', r'^S rsc ', 'resource-table / virtio status events'),
    ('pci', r'^S pci ', 'PCI command / MSI config / link events'),
    ('hook', r'^S hook', 'sim_ctl hook events'),
    ('other', r'', 'anything else'),
]
CATS = [(n, re.compile(r), d) for n, r, d in CATS]
SEQ_RE = re.compile(r'(\bdata=)([0-9a-f]{2})')
SHA_RE = re.compile(r'\bsha=[0-9a-f]+')
ADDR_RE = re.compile(r' 0x[0-9a-f]+((?: sym=\S+)? val=ap:)')


def cat_of(text):
    for n, r, _ in CATS:
        if r.search(text):
            return n
    return 'other'


def mask_seq(text):
    if text.startswith('S rpmsg.'):
        return SHA_RE.sub('sha=?', SEQ_RE.sub(r'\1??', text, count=1))
    if text.startswith('A ') and ' val=ap:' in text:
        return ADDR_RE.sub(r' 0x?\1', text)
    return None


def kind_of(text):
    return 'seqno' if text.startswith('S rpmsg.') else 'addr'


def load(path, cut):
    tr = tnorm.parse_file(path)
    if not tr.lines:
        raise SystemExit('p3-rawcat: %s: no parseable transcript line' % path)
    nm = tnorm.normalize(tr, 'raw', cut=cut)
    return nm, ['%s %s' % (r.cls, r.event) for r in nm.records]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[1])
    ap.add_argument('--no-cut', action='store_true')
    ap.add_argument('--examples', type=int, default=2)
    ap.add_argument('a')
    ap.add_argument('b')
    args = ap.parse_args(argv)
    A, la = load(args.a, not args.no_cut)
    B, lb = load(args.b, not args.no_cut)
    print('a: %s (%d raw records%s)' % (args.a, len(la), ', cut at line %d' % A.cut[0] if A.cut_found else ', no __END__'))
    print('b: %s (%d raw records%s)' % (args.b, len(lb), ', cut at line %d' % B.cut[0] if B.cut_found else ', no __END__'))
    sm = difflib.SequenceMatcher(None, la, lb, autojunk=False)
    da, db = [], []
    equal = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == 'equal':
            equal += i2 - i1
            continue
        da += la[i1:i2]
        db += lb[j1:j2]
    print('aligned equal records: %d; changed: a %d, b %d' % (equal, len(da), len(db)))
    if not da and not db:
        print('verdict: RAW IDENTICAL')
        return 0
    stats = OrderedDict((n, Counter()) for n, _, _ in CATS)
    ex = OrderedDict((n, {'a': [], 'b': []}) for n, _, _ in CATS)
    ca, cb = Counter(da), Counter(db)
    # moved: identical text on both sides
    moved = ca & cb
    ra, rb = ca - moved, cb - moved
    for t, k in moved.items():
        stats[cat_of(t)]['moved'] += k
    # seqno-only (rpmsg): equal after masking data byte 0 and sha=
    ma, mb = Counter(), Counter()
    for t, k in ra.items():
        if mask_seq(t):
            ma[mask_seq(t)] += k
    for t, k in rb.items():
        if mask_seq(t):
            mb[mask_seq(t)] += k
    seqm = ma & mb
    used_a, used_b = Counter(seqm), Counter(seqm)
    for t, k in sorted(ra.items()):
        c = cat_of(t)
        m = mask_seq(t)
        if m:
            take = min(k, used_a[m])
            if take:
                used_a[m] -= take
                stats[c][kind_of(t)] += take
                k -= take
        if k:
            stats[c]['a-only'] += k
            if len(ex[c]['a']) < args.examples:
                ex[c]['a'].append(t)
    for t, k in sorted(rb.items()):
        c = cat_of(t)
        m = mask_seq(t)
        if m:
            take = min(k, used_b[m])
            if take:
                used_b[m] -= take
                k -= take
        if k:
            stats[c]['b-only'] += k
            if len(ex[c]['b']) < args.examples:
                ex[c]['b'].append(t)
    print('%-16s %7s %7s %7s %7s %7s  %s' % ('category', 'a-only', 'b-only', 'moved', 'seqno', 'addr', 'description'))
    tot = Counter()
    for n, _, d in CATS:
        s = stats[n]
        if not sum(s.values()):
            continue
        tot.update(s)
        print('%-16s %7d %7d %7d %7d %7d  %s' % (n, s['a-only'], s['b-only'], s['moved'], s['seqno'], s['addr'], d))
    print('%-16s %7d %7d %7d %7d %7d' % ('TOTAL', tot['a-only'], tot['b-only'], tot['moved'], tot['seqno'], tot['addr']))
    print('examples (first %d per side):' % args.examples)
    for n, _, _ in CATS:
        for side in ('a', 'b'):
            for t in ex[n][side]:
                print('  %-16s %s: %s' % (n, side, t if len(t) < 200 else t[:197] + '...'))
    print('verdict: RAW DIFFERENT')
    return 1


if __name__ == '__main__':
    sys.exit(main())
