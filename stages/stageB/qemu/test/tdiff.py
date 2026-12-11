#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
tdiff.py - compare two vivian-ep transcripts (device-spec.md section 14.3; docs/transcript-v2.md).

  tdiff.py [--semantic|--raw|--strict] [options] A.transcript B.transcript

Modes
  --semantic (default)  normalise both with tnorm (N1-N18), split by stream; order is compared
                        inside a stream only (N8); class X compared separately as a set; streams
                        or fields present on one side only are differences unless the allow-list
                        (N18) names them; 0xa55 path differs -> rsc/vq*/rpmsg.* skipped (N16);
                        both cut at the runner's 'echo __END__' hook (N17).
  --raw                 N1/N2/N7(cfg)/N17 only, one global sequence (same-kernel determinism).
  --strict              semantic transforms, one global sequence, mode= kept (N8 --strict).

Options
  --allow FILE          allow-list (default: tdiff-allow.txt next to this script); --no-allow
  --stream GLOB         compare only matching streams (repeatable)
  --keep-cfg / --include-b / --include-mask / --no-cut / --ape global|stream   (as tnorm)
  --x compare|info|ignore   class X handling (default compare: differences count)
  --regs info|compare   store-only register summary (N7) regs.<space>: 'info' (default for
                        --semantic: own section; a difference counts unless an allow-list
                        'record' entry for that side covers it, P3 fix V5) or 'compare'
                        (ordinary streams; default for --strict)
  --counts compare|info N12 event counts (kick / notify / msi per vector / ipc-ack / vq-used per
                        queue): compared, a difference counts unless an allow-list 'count'
                        entry names exactly that delta (default compare, P3 fix V4)
  --batch-tolerance     counters that depend on how many receive events the AP handles per
                        interrupt or how kicks / notifications are coalesced (the batching
                        class BATCH_COUNT_RE: vq0 kicks / (2,0) kick words 0x1 and 0x3, vq0
                        notifies / (4,0) notify words, MSI 11) may differ by max(1, 5 % of side
                        a) without counting; every tolerated delta is printed as an info line.
                        Never tolerated: a class counter that is 0 on one side (coalescing
                        merges notifications, it never removes all of them) and every counter
                        outside the class (per buffer: vq-used; per message: vq1 kick, (2,0)
                        kick word 0x2, ipc-ack, tx-ack MSI ...), which stay exact.
                        Off by default in tdiff itself (a missing kick then counts); the P3
                        comparison difftest/compare.sh turns it on (O-2, docs/p3-fixes.md
                        section 7: batching counters are not part of the observable contract;
                        virtio lets a driver coalesce kicks / notifications)
  --context N           context records around a difference (default 2)
  --max-lines N         stop printing a stream's diff after N lines (default 60)
  --quiet               summary only
  --label-a NAME / --label-b NAME   names used in the output (default: file names)

Exit status: 0 no difference, 1 differences, 2 error (unreadable input, empty transcript,
allow-list syntax error).
"""
import argparse
import difflib
import fnmatch
import os
import re
import shlex
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tnorm  # noqa: E402

DEFAULT_ALLOW = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'tdiff-allow.txt')
# N12 counters whose value depends on batching (receive events handled per AP interrupt / per
# device notification), i.e. on timing between kernels: the AP re-adds rx buffers and kicks once
# per rx callback run (and a kick not yet taken by the mailbox controller covers the next one),
# the device notifies (MSI 11) once per delivery batch (P3 fix V4; used by the P3 matrix since
# O-2, docs/p3-fixes.md section 7). Per-buffer (vq-used) and per-message counters are not here.
BATCH_COUNT_RE = re.compile(r'^(vq0 (kick|notify) q=0|ipc\.d2c0 kick-word w=\[0x[13]\]|'
                            r'ipc\.d4c0 notify-word w=\[0x[123]\]|pci msi v=11)$')
REF_RE = re.compile(r'(§\s?\d+(\.\d+)*|docs/[\w./-]+\.md|[\w-]+\.md\s*§?\d*)')


class AllowError(Exception):
    pass


class AllowEntry(object):
    def __init__(self, kind, args, opts, lineno, text):
        self.kind, self.args, self.opts, self.lineno, self.text = kind, args, opts, lineno, text
        self.side = opts.get('side', 'any')
        self.used = 0
        self.regex = None
        if kind == 'record':
            self.regex = re.compile(args[1])

    def side_ok(self, side):
        return self.side in ('any', side)


class AllowList(object):
    """N18 allow-list. Entry syntax (shell-like quoting, one per line, '#' comments):
       stream <stream-glob> [side=a|b|any] reason="..." ref="§..."
       field  <stream-glob> <event-glob> <key> reason=... ref=...
       record <stream-glob> <python-regex over the record text> [side=..] reason=... ref=...
       xevent <stream-glob> <event-glob> [side=..] reason=... ref=...
       count  <stream-glob> <key-glob> side=a|b delta=N[/cycle] reason=... ref=...
    reason and ref are mandatory; ref must cite a spec section (§N[.M]) or a docs/*.md file.
    A count entry allows exactly 'side has N more' (N per link cycle with /cycle) for the N12
    counter '<stream> <key>' (e.g. 'pci msi v=22')."""
    ARGC = {'stream': 1, 'field': 3, 'record': 2, 'xevent': 2, 'count': 2}

    def __init__(self, path=None):
        self.path = path
        self.entries = []
        if path:
            self._load(path)

    def _load(self, path):
        with open(path, encoding='utf-8') as f:
            for no, line in enumerate(f, 1):
                s = line.strip()
                if not s or s.startswith('#'):
                    continue
                try:
                    words = shlex.split(s, comments=True)
                except ValueError as e:
                    raise AllowError('%s:%d: %s' % (path, no, e))
                if not words:
                    continue
                kind = words[0]
                if kind not in self.ARGC:
                    raise AllowError('%s:%d: unknown entry kind %r' % (path, no, kind))
                args = [w for w in words[1:] if '=' not in w or kind == 'record' and
                        not re.match(r'^(side|reason|ref)=', w)]
                opts = dict(w.split('=', 1) for w in words[1:]
                            if re.match(r'^(side|reason|ref|delta)=', w))
                if kind == 'count':
                    args = [w for w in words[1:] if not re.match(r'^(side|reason|ref|delta)=', w)]
                    if opts.get('side') not in ('a', 'b') or \
                            not re.match(r'^\d+(/cycle)?$', opts.get('delta', '')):
                        raise AllowError('%s:%d: count needs side=a|b and delta=N[/cycle]'
                                         % (path, no))
                if len(args) != self.ARGC[kind]:
                    raise AllowError('%s:%d: %s needs %d argument(s), got %d' %
                                     (path, no, kind, self.ARGC[kind], len(args)))
                if not opts.get('reason', '').strip():
                    raise AllowError('%s:%d: missing reason=' % (path, no))
                if not REF_RE.search(opts.get('ref', '')):
                    raise AllowError('%s:%d: ref= must cite a spec section (§N.M) or docs/*.md'
                                     % (path, no))
                if opts.get('side', 'any') not in ('a', 'b', 'any'):
                    raise AllowError('%s:%d: side must be a, b or any' % (path, no))
                try:
                    self.entries.append(AllowEntry(kind, args, opts, no, s))
                except re.error as e:
                    raise AllowError('%s:%d: bad regex: %s' % (path, no, e))

    def _match(self, kind, *vals, side='any'):
        for e in self.entries:
            if e.kind != kind or not e.side_ok(side):
                continue
            if all(fnmatch.fnmatchcase(v, g) for v, g in zip(vals, e.args)):
                return e
        return None

    def field_keys(self, stream, event):
        keys = set()
        for e in self.entries:
            if e.kind == 'field' and fnmatch.fnmatchcase(stream, e.args[0]) and \
                    fnmatch.fnmatchcase(event, e.args[1]):
                keys.add(e.args[2])
                e.used += 1
        return keys

    def stream_allowed(self, stream, side):
        e = self._match('stream', stream, side=side)
        if e:
            e.used += 1
        return e

    def xevent_allowed(self, stream, event, side):
        e = self._match('xevent', stream, event, side=side)
        if e:
            e.used += 1
        return e

    def count_allowed(self, key, delta, side, cycles):
        """delta = count(side) - count(other side) > 0"""
        stream, _, rest = key.partition(' ')
        for e in self.entries:
            if e.kind != 'count' or e.side != side:
                continue
            if not (fnmatch.fnmatchcase(stream, e.args[0]) and
                    fnmatch.fnmatchcase(rest, e.args[1])):
                continue
            d = e.opts['delta']
            want = int(d.split('/')[0]) * (cycles if d.endswith('/cycle') else 1)
            if want == delta:
                e.used += 1
                return e
        return None

    def record_filter(self, recs, side, other=None):
        """Drop records matched by a 'record' entry for side. other: the records of the other
        side; a record present there too (same full text) is not a difference and is kept, so a
        side-specific entry never makes a comparison of a run with itself unequal."""
        out, dropped = [], 0
        others = set(r.full() for r in other) if other is not None else set()
        for r in recs:
            hit = None
            if r.full() in others:
                out.append(r)
                continue
            for e in self.entries:
                if e.kind == 'record' and e.side_ok(side) and \
                        fnmatch.fnmatchcase(r.stream, e.args[0]) and e.regex.search(r.text()):
                    hit = e
                    break
            if hit:
                hit.used += 1
                dropped += 1
            else:
                out.append(r)
        return out, dropped


def load(path, mode, a, allow):
    try:
        tr = tnorm.parse_file(path)
    except OSError as e:
        raise SystemExit('tdiff: %s' % e)
    if not tr.lines:
        raise SystemExit('tdiff: %s: no parseable transcript line' % path)
    nm = tnorm.normalize(tr, mode, keep_cfg=a.keep_cfg, include_b=a.include_b,
                         include_mask=a.include_mask, cut=not a.no_cut,
                         ape=a.ape or ('stream' if mode != 'raw' else 'global'),
                         allow=allow if mode != 'raw' else None, regs=a.regs)
    if a.stream:
        tnorm.select(nm, a.stream, None)
    return nm


def describe(label, nm):
    cut = 'cut at line %d (%s)' % (nm.cut[0], nm.cut[1]) if nm.cut_found else 'no __END__ marker'
    bad = ', %d unparsed line(s)' % len(nm.bad) if nm.bad else ''
    return '%s: %s (%s, %d lines, %s%s)' % (label, nm.name, nm.version, nm.nlines, cut, bad)


def seq_diff(la, lb, ctx, maxl, src_a=None, src_b=None, indent='    '):
    """difflib opcodes -> printable lines; la/lb: lists of strings"""
    out = []
    sm = difflib.SequenceMatcher(None, la, lb, autojunk=False)
    for grp in sm.get_grouped_opcodes(ctx):
        i1, j1 = grp[0][1], grp[0][3]
        out.append('%s@@ a#%d b#%d @@' % (indent, i1 + 1, j1 + 1))
        for tag, a1, a2, b1, b2 in grp:
            if tag == 'equal':
                for k in range(a1, a2):
                    out.append('%s  %s' % (indent, la[k]))
                continue
            for k in range(a1, a2):
                out.append('%s- %s%s' % (indent, la[k],
                                         '   [a:L%d]' % src_a[k] if src_a and src_a[k] else ''))
            for k in range(b1, b2):
                out.append('%s+ %s%s' % (indent, lb[k],
                                         '   [b:L%d]' % src_b[k] if src_b and src_b[k] else ''))
        if len(out) > maxl:
            out = out[:maxl] + ['%s... (diff truncated, --max-lines)' % indent]
            break
    return out


def compare_raw(A, B, a, la, lb):
    ta = ['%s %s' % (r.cls, r.event) for r in A.records]
    tb = ['%s %s' % (r.cls, r.event) for r in B.records]
    out = [describe('a', A), describe('b', B), 'mode: raw (N1, N2, N7 cfg%s, N17)' %
           (' kept' if a.keep_cfg else ' dropped')]
    ndiff = 0
    if ta == tb:
        out.append('raw: IDENTICAL (%d lines)' % len(ta))
    else:
        sm = difflib.SequenceMatcher(None, ta, tb, autojunk=False)
        ndiff = sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in sm.get_opcodes()
                    if tag != 'equal')
        out.append('raw: DIFFERENT (a %d lines, b %d lines, %d changed)' % (len(ta), len(tb),
                                                                           ndiff))
        if not a.quiet:
            out += seq_diff(ta, tb, a.context, a.max_lines * 4,
                            [r.src for r in A.records], [r.src for r in B.records])
    out.append('verdict: %s' % ('IDENTICAL' if not ndiff else 'DIFFERENT'))
    return out, (1 if ndiff else 0)


def info_table(A, B, la, lb):
    keys = sorted(set(A.info) | set(B.info))
    rows = [(k, A.info.get(k, 0), B.info.get(k, 0)) for k in keys
            if A.info.get(k, 0) or B.info.get(k, 0)]
    if not rows:
        return []
    w = max(len(k) for k, _, _ in rows)
    out = ['info (not compared; a = %s, b = %s):' % (la, lb), '  %-*s %8s %8s' % (w - 2, '', 'a', 'b')]
    for k, x, y in rows:
        out.append('  %-*s %8d %8d%s' % (w - 2, k, x, y, '' if x == y else '   *'))
    return out


def compare_semantic(A, B, a, allow, la, lb):
    out = [describe('a', A), describe('b', B)]
    out.append('mode: %s; allow-list: %s (%d entries); X: %s' % (
        a.mode, allow.path or 'none', len(allow.entries), a.x))
    ndiff = 0
    findings = []
    # allow-list 'record' entries
    arecs, brecs = list(A.records), list(B.records)
    A.records, da = allow.record_filter(arecs, 'a', brecs)
    B.records, db = allow.record_filter(brecs, 'b', arecs)
    if da or db:
        out.append('allow-list record entries dropped: a %d, b %d' % (da, db))
    # N17 marker present on one side only
    if A.cut_found != B.cut_found:
        ndiff += 1
        findings.append('N17: __END__ marker only in %s: tails are not comparable' %
                        ('a' if A.cut_found else 'b'))
    # N16
    skip_n16 = False
    # N16 applies when both sides delivered 0xa55 and a common link cycle used another path; a
    # 0xa55 missing on one side is an ordinary difference (shown stream by stream)
    if A.a55_paths and B.a55_paths and any(x != y for x, y in zip(A.a55_paths, B.a55_paths)):
        skip_n16 = True
        ndiff += 1
        findings.append('N16: 0xa55 path differs (a=%s, b=%s): streams rsc, vq0, vq1, rpmsg.* '
                        'not compared' % (','.join(A.a55_paths) or 'none',
                                          ','.join(B.a55_paths) or 'none'))
    if a.mode == 'strict':
        ta = [r.full() for r in A.records if not (skip_n16 and
                                                  tnorm.N16_STREAM_RE.match(r.stream))]
        tb = [r.full() for r in B.records if not (skip_n16 and
                                                  tnorm.N16_STREAM_RE.match(r.stream))]
        if ta != tb:
            sm = difflib.SequenceMatcher(None, ta, tb, autojunk=False)
            n = sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in sm.get_opcodes()
                    if tag != 'equal')
            ndiff += n
            findings.append('strict: global sequence differs (%d records)' % n)
            if not a.quiet:
                findings += seq_diff(ta, tb, a.context, a.max_lines * 4)
        stats = 'strict: a %d records, b %d records' % (len(ta), len(tb))
    else:
        sa, sb = A.streams(), B.streams()
        names = sorted(set(sa) | set(sb))
        same = differ = skipped = onesided = allowed = 0
        for s in names:
            if skip_n16 and tnorm.N16_STREAM_RE.match(s):
                skipped += 1
                continue
            if s not in sa or s not in sb:
                side = 'a' if s in sa else 'b'
                e = allow.stream_allowed(s, side)
                n = len(sa.get(s) or sb.get(s))
                if e:
                    allowed += 1
                    out.append('stream %s: only in %s (%d records) - allowed (allow-list line %d)'
                               % (s, side, n, e.lineno))
                    continue
                onesided += 1
                ndiff += 1
                findings.append('--- stream %s: ONLY IN %s (%d records)' % (s, side.upper(), n))
                if not a.quiet:
                    recs = sa.get(s) or sb.get(s)
                    for r in recs[:a.max_lines]:
                        findings.append('    %s %s%s' % ('-' if side == 'a' else '+', r.text(),
                                                       '   [%s:L%d]' % (side, r.src) if r.src
                                                       else ''))
                continue
            ta = [r.text() for r in sa[s]]
            tb = [r.text() for r in sb[s]]
            if ta == tb:
                same += 1
                continue
            differ += 1
            sm = difflib.SequenceMatcher(None, ta, tb, autojunk=False)
            n = sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in sm.get_opcodes()
                    if tag != 'equal')
            ndiff += n
            findings.append('--- stream %s: DIFFERENT (a %d records, b %d records, %d changed)'
                            % (s, len(ta), len(tb), n))
            if not a.quiet:
                findings += seq_diff(ta, tb, a.context, a.max_lines,
                                     [r.src for r in sa[s]], [r.src for r in sb[s]])
        stats = ('streams: %d compared, %d identical, %d different, %d one-sided (+%d allowed), '
                 '%d skipped (N16)' % (same + differ, same, differ, onesided, allowed, skipped))
    # class X: separate set comparison
    xstat = 'X: not compared'
    if a.x != 'ignore':
        xa = dict((r.full(), r) for r in A.xrecords if not (skip_n16 and
                                                           tnorm.N16_STREAM_RE.match(r.stream)))
        xb = dict((r.full(), r) for r in B.xrecords if not (skip_n16 and
                                                           tnorm.N16_STREAM_RE.match(r.stream)))
        only = []
        for key, side, r in [(k, 'a', xa[k]) for k in sorted(set(xa) - set(xb))] + \
                [(k, 'b', xb[k]) for k in sorted(set(xb) - set(xa))]:
            e = allow.xevent_allowed(r.stream, r.event, side)
            if e:
                out.append('X only in %s: %s - allowed (allow-list line %d)' % (side, key,
                                                                               e.lineno))
                continue
            only.append((side, r))
        xstat = 'X: a %d, b %d unique records, %d differ%s' % (
            len(xa), len(xb), len(only), ' (info only)' if a.x == 'info' and only else '')
        if only:
            findings.append('--- class X (set): %d record(s) on one side only%s' % (
                len(only), ' [--x info: not counted]' if a.x == 'info' else ''))
            for side, r in only[:a.max_lines]:
                findings.append('    %s %s   [%s:L%d]' % ('-' if side == 'a' else '+', r.full(),
                                                         side, r.src))
            if a.x == 'compare':
                ndiff += len(only)
    # store-only register summary (--regs info): listed; a difference counts unless an
    # allow-list 'record' entry for that side covers it (P3 fix V5)
    rstat = None
    if a.mode != 'strict' and (A.regrecords or B.regrecords):
        ra = [r.full() for r in A.regrecords]
        rb = [r.full() for r in B.regrecords]
        if ra == rb:
            rstat = 'regs: identical (%d records)' % len(ra)
        else:
            nall = nbad = 0
            out.append('--- regs: store-only register summary differs (%s)' % tnorm.REGS_INFO_NOTE)
            for side, recs, other in (('a', A.regrecords, rb), ('b', B.regrecords, ra)):
                for r in recs:
                    if r.full() in other:
                        continue
                    kept, _ = allow.record_filter([r], side)
                    if kept:
                        nbad += 1
                        findings.append('--- regs: %s %s   [only in %s, not allow-listed]'
                                        % ('-' if side == 'a' else '+', r.full(), side))
                    else:
                        nall += 1
                        out.append('    %s %s   (allow-listed, side %s)'
                                   % ('-' if side == 'a' else '+', r.full(), side))
            ndiff += nbad
            rstat = ('regs: a %d, b %d records, %d difference(s) allow-listed, %d counted'
                     % (len(ra), len(rb), nall, nbad))
    # N12 counts (P3 fix V4): compared, allow-list 'count' entries name exact deltas
    cstat = None
    if a.counts != 'ignore':
        keys = sorted(set(A.counts) | set(B.counts))
        if skip_n16:
            keys = [k for k in keys if not tnorm.N16_STREAM_RE.match(k.split(' ', 1)[0])]
        cyc = A.cycles if A.cycles == B.cycles else max(A.cycles, B.cycles)
        nall = nbad = nbatch = 0
        for k in keys:
            ca, cb = A.counts.get(k, 0), B.counts.get(k, 0)
            if ca == cb:
                continue
            side, delta = ('a', ca - cb) if ca > cb else ('b', cb - ca)
            e = allow.count_allowed(k, delta, side, cyc)
            tol = max(1, -(-ca * 5 // 100))
            batch = a.batch_tolerance and BATCH_COUNT_RE.match(k)
            if e:
                nall += 1
                out.append('count %s: a %d, b %d - allowed (allow-list line %d)'
                           % (k, ca, cb, e.lineno))
            elif batch and ca > 0 and cb > 0 and delta <= tol:
                nbatch += 1
                out.append('count %s: a %d, b %d - within the batching tolerance %d (info)'
                           % (k, ca, cb, tol))
            else:
                nbad += 1
                why = ''
                if batch:
                    why = (' [batching class, but 0 on one side: not tolerated]' if not (ca and cb)
                           else ' [batching class, beyond the tolerance %d]' % tol)
                findings.append('--- count %s: a %d, b %d%s%s' % (k, ca, cb, why,
                                ' [--counts info: not counted]' if a.counts == 'info' else ''))
        if a.counts == 'compare':
            ndiff += nbad
        cstat = ('counts: %d keys, %d identical, %d allow-listed, %d within batching tolerance, '
                 '%d different%s (link cycles a %d, b %d)' % (
                     len(keys), len(keys) - nall - nbad - nbatch, nall, nbatch, nbad,
                     ' (info only)' if a.counts == 'info' and nbad else '', A.cycles, B.cycles))
    out += findings
    out.append('=== summary')
    out.append(stats)
    out.append(xstat)
    if rstat:
        out.append(rstat)
    if cstat:
        out.append(cstat)
    out.append('N16: a55 path a=%s b=%s%s' % (','.join(A.a55_paths) or 'none',
                                              ','.join(B.a55_paths) or 'none',
                                              ' (DIFFERENT: dependent streams skipped)'
                                              if skip_n16 else ''))
    unused = [e for e in allow.entries if not e.used]
    if allow.entries:
        out.append('allow-list: %d entries used, %d unused%s' % (
            len(allow.entries) - len(unused), len(unused),
            ''.join('\n  unused line %d: %s' % (e.lineno, e.text) for e in unused)))
    if not a.quiet:
        out += info_table(A, B, la, lb)
    out.append('verdict: %s%s' % ('IDENTICAL' if not ndiff else 'DIFFERENT',
                                  '' if not ndiff else ' (%d difference(s))' % ndiff))
    return out, (1 if ndiff else 0)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[1],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument('--semantic', dest='mode', action='store_const', const='semantic')
    g.add_argument('--raw', dest='mode', action='store_const', const='raw')
    g.add_argument('--strict', dest='mode', action='store_const', const='strict')
    ap.add_argument('--allow', default=None)
    ap.add_argument('--no-allow', action='store_true')
    ap.add_argument('--stream', action='append', default=[])
    ap.add_argument('--keep-cfg', action='store_true')
    ap.add_argument('--include-b', action='store_true')
    ap.add_argument('--include-mask', action='store_true')
    ap.add_argument('--no-cut', action='store_true')
    ap.add_argument('--ape', choices=('global', 'stream'), default=None)
    ap.add_argument('--x', choices=('compare', 'info', 'ignore'), default='compare')
    ap.add_argument('--regs', choices=('info', 'compare'), default=None)
    ap.add_argument('--counts', choices=('compare', 'info', 'ignore'), default='compare')
    ap.add_argument('--batch-tolerance', action='store_true')
    ap.add_argument('--context', type=int, default=2)
    ap.add_argument('--max-lines', type=int, default=60)
    ap.add_argument('--quiet', action='store_true')
    ap.add_argument('--label-a', default=None)
    ap.add_argument('--label-b', default=None)
    ap.add_argument('a')
    ap.add_argument('b')
    a = ap.parse_args(argv)
    a.mode = a.mode or 'semantic'
    try:
        if a.no_allow:
            allow = AllowList(None)
        else:
            path = a.allow or DEFAULT_ALLOW
            if a.allow is None and not os.path.exists(path):
                allow = AllowList(None)
            else:
                allow = AllowList(path)
    except (AllowError, OSError) as e:
        sys.stderr.write('tdiff: allow-list: %s\n' % e)
        return 2
    try:
        A = load(a.a, a.mode, a, allow)
        B = load(a.b, a.mode, a, allow)
    except SystemExit as e:
        sys.stderr.write('%s\n' % e)
        return 2
    la = a.label_a or os.path.basename(a.a)
    lb = a.label_b or os.path.basename(a.b)
    if a.mode == 'raw':
        out, rc = compare_raw(A, B, a, la, lb)
    else:
        out, rc = compare_semantic(A, B, a, allow, la, lb)
    sys.stdout.write('\n'.join(out) + '\n')
    return rc


if __name__ == '__main__':
    sys.exit(main())
