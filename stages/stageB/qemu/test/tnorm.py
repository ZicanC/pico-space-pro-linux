#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
tnorm.py - normalise a vivian-ep transcript (v2, v1 tolerated) into a canonical text form.

Specification: docs/device-spec.md section 14 (line format 14.1, vocabulary 14.2, normalisation
rules N1-N18 of 14.3); interpretation details and deviations: docs/transcript-v2.md.

  tnorm.py [--semantic|--raw|--strict] [options] TRANSCRIPT [-o OUT]

Modes
  --semantic (default)  N1-N20: per-stream canonical records, grouped by stream (sorted), then the
                        X class and the not-compared info counters. This is what tdiff --semantic
                        compares.
  --raw                 N1 (seq), N2 (@ns), N7 cfg drop (unless --keep-cfg), N17 cut only; global
                        order; v1 lines are rewritten into the v2 shape.
  --strict              --semantic transforms, but one global sequence and mode=/n= kept (N8 --strict).

Options
  --stream GLOB         only streams matching GLOB (repeatable; fnmatch syntax, e.g. 'rpmsg.*')
  --cls LETTERS         only these classes (subset of ADSBX)
  --keep-cfg            keep raw config-space access lines (N7 drops them)
  --include-b           keep class B (background) lines
  --include-mask        keep the pci.mask stream (N7 excludes it from semantic comparison)
  --no-cut              ignore the 'hook cmd=echo args=__END__' marker (N17)
  --ape global|stream   ape#k / ap:?k numbering: model's run-global numbers, or renumbered per
                        stream in first-appearance order (default for --semantic: stream)
  --global-order        semantic records in transcript order (with the stream as first column)
  --no-info             do not print the info / X / regs sections
  --regs info|compare   store-only register summary regs.<space> (N7): 'info' = printed in its
                        own '== regs' section (default for --semantic); tdiff compares that
                        section and counts every difference not covered by an allow-list
                        'record' entry (P3 fix V5: only stock's iATU-clear-loop aliases on the
                        mailbox DSET registers are allow-listed, side a); 'compare' = ordinary
                        regs.<space> streams (default for --strict)
  -o OUT                write to OUT instead of stdout

Exit status: 0 ok, 2 error (unreadable file, no parseable line, bad option).
The module is also imported by tdiff.py (normalize(), parse_file()).
"""
import argparse
import fnmatch
import re
import sys
from collections import Counter, OrderedDict

TOOL_VERSION = 'tnorm 2'
REGS_INFO_NOTE = ('store-only registers (N7 summary): compared by tdiff, allow-list record '
                  'entries apply (docs/p3-reference.md, docs/p3-fixes.md V5)')
COUNTS_NOTE = ('N12 counts (compared by tdiff; allow-list count entries apply, '
               'docs/p3-fixes.md V4)')

# ------------------------------------------------------------------------------- spec tables

# BAR sizes (device-spec 1)
BAR_SIZE = {0: 0x10000, 2: 0x4000, 4: 0x8000000}

# reference iATU windows (device-spec 3.3): region i -> (bar, bar offset, V target, size)
IATU_REF = [
    (2, 0x0000, 0x40000000, 0x1000),
    (2, 0x1000, 0x40613000, 0x1000),
    (2, 0x2000, 0x40800000, 0x1000),
    (2, 0x3000, 0x40801000, 0x1000),
    (4, 0x000000, 0x201c00000, 0x200000),
    (4, 0x200000, 0x20400000, 0x20000),
    (4, 0x220000, 0x27fc00000, 0x200000),
    (4, 0x420000, 0x40208000, 0x1000),
    (4, 0x421000, 0x20c421000, 0x7bdf000),
]
IATU_BASE, IATU_END, IATU_STRIDE, IATU_IB = 0x5000, 0x8000, 0x200, 0x100
ATU_REGS = {0x00: 'CTRL1', 0x04: 'CTRL2', 0x08: 'LOWER_BASE', 0x0c: 'UPPER_BASE',
            0x10: 'LIMIT', 0x14: 'LOWER_TARGET', 0x18: 'UPPER_TARGET', 0x20: 'UPPER_LIMIT'}
HDMA_BASE, HDMA_END = 0x4000, 0x5000
MBX_BASE, MBX_END = 0x8000, 0x9000

# PL320 channel registers (device-spec 5.2)
CHAN_REGS = ['SOURCE', 'DSET', 'DCLEAR', 'DSTATUS', 'MODE', 'MSET', 'MCLEAR', 'MSTATUS',
             'SEND', 'DR0', 'DR1', 'DR2', 'DR3', 'DR4', 'DR5', 'DR6']
DECODED_CHAN_REGS = set(CHAN_REGS[8:])          # SEND, DR0..DR6: decoded into ipc-* events
# mailbox spaces: space -> (domain, channel count) (device-spec 5.1)
MBOX_SPACES = {'plc.scp': (1, 3), 'plc.a55': (2, 3), 'plc.sh0': (3, 3), 'plc.sh1': (5, 3),
               'mbx': (4, 9)}
# BAR2 pages behind the reference windows 0-3 (v1 / stub-phase conversion only)
BAR2_PAGES = {0: 'plc.scp', 1: 'plc.a55', 2: 'plc.sh0', 3: 'plc.sh1'}
# BAR4 trapped pages behind the reference windows (v1 / stub-phase conversion only)
BAR4_IO = [(0x420000, 0x1000, 'cpuss', 'pm'), (0x6500000, 0x2000, 'rsc', 'rsc'),
           (0x7c00000, 0x2000, 'lqtbl', 'lq')]
CPUSS_SYMS = {0x238: 'SUSPEND', 0x240: 'RESUME'}

# resource table entry 0 (device-spec 8.2): (offset, size, name)
def _rsc_fields():
    f = [(0x000, 4, 'cvdev_cnt'), (0x004, 4, 'rsv004'), (0x008, 4, 'chan_num'),
         (0x00c, 4, 'rsv00c'), (0x010, 8, 'shm_phys'), (0x018, 8, 'shm_size'),
         (0x020, 4, 'peer_domain'), (0x024, 4, 'peer_ipc_ep'), (0x028, 4, 'peer_ipc_tx_chan'),
         (0x02c, 4, 'peer_ipc_rx_chan')]
    for i in range(8):
        c = 0x30 + i * 0x28
        f += [(c, 32, 'chan%d.name' % i), (c + 0x20, 4, 'chan%d.src' % i),
              (c + 0x24, 4, 'chan%d.dst' % i)]
    f += [(0x170, 1, 'status'), (0x171, 1, 'vstatus'), (0x172, 2, 'rsv172'), (0x174, 4, 'num'),
          (0x178, 4, 'align'), (0x17c, 4, 'rsv17c')]
    for i in range(2):
        v = 0x180 + i * 0x20
        f += [(v, 8, 'vring%d.dma' % i), (v + 8, 8, 'vring%d.da' % i),
              (v + 0x10, 8, 'vring%d.va' % i), (v + 0x18, 4, 'vring%d.num' % i),
              (v + 0x1c, 4, 'vring%d.align' % i)]
    f += [(0x1c0, 8, 'bufs_dma'), (0x1c8, 8, 'bufs_da'), (0x1d0, 8, 'bufs_va'),
          (0x1d8, 4, 'bufs_len'), (0x1dc, 4, 'rsv1dc'), (0x1e0, 8, 'master_shm_dma'),
          (0x1e8, 8, 'master_shm_size'), (0x1f0, 8, 'slave_shm_dma'),
          (0x1f8, 8, 'slave_shm_size')]
    return f


RSC_FIELDS = _rsc_fields()
RSC_STATUS = 0x170
RSC_DMA_FIELDS = {'vring0.dma': 0x180, 'vring1.dma': 0x1a0, 'bufs_dma': 0x1c0}

# N12: semantic comparison drops these events (their counts are reported as info)
N12_DROP_EVENTS = {'kick', 'notify', 'msi', 'ipc-ack', 'vq-used',
                   # index write-backs, should the model ever log them (docs/transcript-v2.md)
                   'ring-wb', 'ring-idx', 'vring-idx', 'used-idx', 'avail-idx'}
KICK_WORDS = {'[0x1]', '[0x2]', '[0x3]'}       # raw virtio kick words on the (2,0) ring
NOTIFY_WORDS = {'[0x1]', '[0x2]'}              # vq notifications on the (4,0) ring
# keys dropped from S/D records in semantic mode: event -> keys ('*' = every event)
SEM_DROP_KEYS = {'*': {'raw'},                 # N4: raw AP endpoint address not compared
                 'hs': {'retry'},              # N7
                 'a55': {'n'},                 # msi-retry counter (N13 absorbs the retries)
                 'ipc-tx': {'mode', 'n', 'len'},   # N8 mode, n derived from w, len=? flag
                 'ipc-rx': {'mode'}}
STRICT_KEEP_KEYS = {'mode', 'n'}               # --strict compares mode (N8)
# X class: volatile keys per event (timing / raw addresses), '*' = every X event
X_DROP_KEYS = {'*': {'raw'},
               'link-down-access': {'n'}, 'rpmsg-v2a-flush': {'n'},
               'hs-req-skipped': {'retry', 'pending'}, 'hs-no-ringinfo': {'retry'},
               'dma-outside-iova': {'addr', 'size'}, 'iatu-bad': {'base', 'limit'},
               'a55-retry-exhausted': {'n'}}
# N13 collapse (consecutive identical records, and repeated blocks of up to RETRY_MAX_PERIOD
# records) only in streams with protocol retries (hs request, 0x22231308, a55 msi-retry, ring
# re-kicks). Other streams (rpmsg.*, trk, pci, iatu, ...) are never collapsed: a duplicated
# frame or command is a difference there (P3 fix V3).
RETRY_STREAM_RE = re.compile(r'^(hs|lq|rsc|lipc\..+|ipc\..+)$')
# repeated blocks (period 2..RETRY_MAX_PERIOD) only where a retry is a multi-record unit (hs
# request rounds, 0xa55 sends); in lipc/ipc/lq a retry is one record (a command re-sent without
# reply), so a whole exchange (tx + rx) seen twice is a real difference (P3 fix V3)
BLOCK_STREAM_RE = re.compile(r'^(hs|rsc)$')
RETRY_MAX_PERIOD = 4
# N16: streams whose comparison depends on the 0xa55 path
N16_STREAM_RE = re.compile(r'^(rsc|vq0|vq1|rpmsg\..+)$')
# N19 (stage B8, docs/b8-integration.md section 3): time-sync pulses triggered relative to
# guest time ('tsync pulse' hook: src=hook) latch a tick / vts that depends on when the command
# reached the model, i.e. on the kernel's timing. For those pulses - and only those - the
# time-dependent values are replaced by 'T' in the pulse record, in the vts words of the
# (4,5) message and in the hook reply text ('tsync pulse', 'tsync now', and 'tsync get' /
# 'tsync last' of such a pulse) together with its sim_ctl reply frame. Sequence numbers,
# coproMcuOffset and everything about pulses of an absolute schedule (src=arm) stay compared.
TSYNC_MSG_STREAM = 'lipc.0x30530705'
TSYNC_MASK = 'T'

# N20 (stage B6, docs/b6-integration.md section 3): the HDMA engine (stream 'hdma').  The AP's
# register accesses to the HDMA block (BAR0+0x4000) are no longer summarised as store-only
# registers (N7): they are the programming sequence of a transfer and are compared per channel
# and direction, in order, with symbolic register names.  Normalisations, each with its reason
# in docs/b6-integration.md section 3.2:
#   a) stream: every record of the block (A and the S/D/X engine records) goes to
#      'hdma.ch<n>.<wr|rd>'; the ch= key stays in the record.
#   b) 'llp' is compared as the Vivian address of the link-list region it designates: the two
#      halves of the register are joined and a bus/BAR form is translated through the reference
#      iATU windows (device-spec 3.3).  Both an AP bus address and a V address are legal
#      (b6-hdma-spec 2.6, b7-boot-spec 4.5) and both name the same memory.
#   c) the MSI configuration of a channel (msi_stop, msi_abort, msi_msgdata, msi_watermark) is
#      compared by the value the engine will use - a snapshot before the next doorbell and one
#      at the end of the window - not by the individual accesses: a multi-MSI device needs a
#      read-back and a fix-up write after dw_edma_probe() (docs/b6-driver.md 3.1) while the
#      stock module writes the final value right away.  The engine uses the value, and a read
#      of the block has no effect on it.
#   d) the AP-side address of a transferred element ('ap:?k') is masked: it is the DMA address
#      of the client's buffer, i.e. a property of the allocator and of the mapping layer.  What
#      was moved is compared by the per-element crc and by the 'done' summary (bytes, crc).
#   e) a scenario of the B6 payload announces itself with the sim_ctl hook 'echo b6:<tag>'; the
#      tag is added to every record of the block as sc=<tag>.  A tag that starts with '~' marks
#      a scenario whose transfers may run in any order (concurrent jobs): for those records the
#      channel number is masked and the records of the tag are compared as a multiset, because
#      which job gets which free channel is a property of the channel allocator, not of the
#      engine contract.  Each channel has its own link-list region, so llp is masked there as
#      well ('ll.*'); in every other scenario it is compared exactly (b).  Everything else
#      (direction, length, crc, counts, doorbells, MSI vectors) stays compared exactly.
#   f) consecutive data elements of one doorbell whose Vivian-side ranges are contiguous are
#      joined into one 'xfer-run' record (its index and the per-element crc go away, the total
#      length stays), and the element count n= of the 'done' record is dropped.  Reason: how a
#      buffer is cut into elements is a property of the mapping layer - the stock module builds
#      the scatter list itself and merges physically adjacent pages, a dmaengine client hands
#      over one entry per page - while what the engine moved is the same.  The content is
#      compared by the 'done' record (bytes and the crc over all moved bytes in order), the
#      number of doorbells and the sequence of link elements stay exact.  For the same reason
#      the element index i= is dropped from every record of the block.
HDMA_REGS = {0x00: 'ch_en', 0x04: 'doorbell', 0x08: 'prefetch', 0x0c: 'handshake',
             0x10: 'llp.lsb', 0x14: 'llp.msb', 0x18: 'cycle_sync', 0x1c: 'transfer_size',
             0x20: 'sar.lsb', 0x24: 'sar.msb', 0x28: 'dar.lsb', 0x2c: 'dar.msb',
             0x30: 'watermark_en', 0x34: 'control1', 0x38: 'func_num', 0x3c: 'qos',
             0x80: 'ch_stat', 0x84: 'int_stat', 0x88: 'int_setup', 0x8c: 'int_clear',
             0x90: 'msi_stop.lsb', 0x94: 'msi_stop.msb', 0x98: 'msi_watermark.lsb',
             0x9c: 'msi_watermark.msb', 0xa0: 'msi_abort.lsb', 0xa4: 'msi_abort.msb',
             0xa8: 'msi_msgdata'}
HDMA_CH_STRIDE, HDMA_DIR_STRIDE = 0x200, 0x100
# written at channel configuration, used when the engine raises an interrupt (N20 c)
HDMA_MSI_REGS = ('msi_stop', 'msi_abort', 'msi_watermark', 'msi_msgdata')
HDMA_AP_MASK = 'ap:*'
HDMA_LL_MASK = 'll.*'          # the list region of a masked channel (N20 e)
HDMA_B6_MARK = 'b6:'           # sim_ctl 'echo b6:<tag>' (N20 e)
# N17 marker: the runner's sim_ctl 'echo __END__' (p0-feasibility.md 8 (g))
DEFAULT_CUT_RE = r'^echo$'
DEFAULT_CUT_ARGS = '__END__'

# ------------------------------------------------------------------------------------ parsing

RE_V2_ACCESS = re.compile(
    r'^(?P<seq>\d+) A (?P<stream>\S+) (?P<rw>[RW]) (?P<space>[^\s+]+)\+0x(?P<off>[0-9a-fA-F]+) '
    r'(?P<size>\d+) (?P<val>0x[0-9a-fA-F]+)(?P<rest>(?: \S+)*)$')
RE_V2_EVENT = re.compile(r'^(?P<seq>\d+) (?P<cls>[DSBXE]) (?P<stream>\S+) (?P<event>\S+)'
                         r'(?: (?P<rest>.*))?$')
RE_V1_ACCESS = re.compile(r'^(?P<seq>\d+) (?P<rw>[RW]) (?P<region>\S+) 0x(?P<off>[0-9a-fA-F]+) '
                          r'(?P<size>\d+) (?P<val>0x[0-9a-fA-F]+)$')
RE_V1_EVENT = re.compile(r'^(?P<seq>\d+) E (?P<event>\S+)(?: (?P<rest>.*))?$')
RE_VTIME = re.compile(r' @\d+$')
RE_APE = re.compile(r'ape#(\d+)')
RE_APQ = re.compile(r'ap:\?(\w+)')


class Line(object):
    """One transcript line in the v2 shape. toks: list of (key or None, value)."""
    __slots__ = ('no', 'cls', 'stream', 'event', 'toks', 'acc', 'synth')

    def __init__(self, no, cls, stream, event=None, toks=None, acc=None, synth=False):
        self.no, self.cls, self.stream, self.event = no, cls, stream, event
        self.toks = toks if toks is not None else []
        self.acc = acc          # dict for class A lines
        self.synth = synth      # synthesised by tnorm (v1 / stub-phase iATU reconstruction)

    def get(self, key, default=None):
        for k, v in self.toks:
            if k == key:
                return v
        return default

    def body(self):
        """v2 text without seq / @ns."""
        if self.cls == 'A':
            a = self.acc
            s = '%s %s %s+0x%x %d 0x%0*x' % (self.stream, a['rw'], a['space'], a['off'],
                                            a['size'], a['size'] * 2, a['val'])
            if a.get('sym'):
                s += ' sym=' + a['sym']
            if a.get('symval'):
                s += ' val=' + a['symval']
            if a.get('count', 1) > 1:
                s += ' x%d' % a['count']
            return 'A ' + s
        return '%s %s %s%s' % (self.cls, self.stream, self.event, fmt_toks(self.toks))


def fmt_toks(toks):
    out = []
    for k, v in toks:
        out.append(v if k is None else '%s=%s' % (k, v))
    return (' ' + ' '.join(out)) if out else ''


def parse_toks(rest):
    toks = []
    if not rest:
        return toks
    for t in rest.split(' '):
        if not t:
            continue
        if '=' in t:
            k, v = t.split('=', 1)
            toks.append((k, v))
        else:
            toks.append((None, t))
    return toks


class Transcript(object):
    def __init__(self, name):
        self.name = name
        self.version = None
        self.lines = []
        self.bad = []           # (line number, text)
        self.nraw = 0


def parse_text(text_lines, name='<input>'):
    tr = Transcript(name)
    for no, raw in enumerate(text_lines, 1):
        s = raw.rstrip('\r\n')
        if not s.strip():
            continue
        if s.startswith('#'):
            if 'transcript v2' in s:
                tr.version = tr.version or 'v2'
            elif 'transcript v1' in s:
                tr.version = tr.version or 'v1'
            continue
        tr.nraw += 1
        s = RE_VTIME.sub('', s)                       # N2
        m = RE_V2_ACCESS.match(s)
        if m:
            acc = {'rw': m.group('rw'), 'space': m.group('space'), 'off': int(m.group('off'), 16),
                   'size': int(m.group('size')), 'val': int(m.group('val'), 16), 'count': 1}
            for t in m.group('rest').split():
                if t.startswith('sym='):
                    acc['sym'] = t[4:]
                elif t.startswith('val='):
                    acc['symval'] = t[4:]
                elif re.match(r'^x\d+$', t):
                    acc['count'] = int(t[1:])
            tr.lines.append(Line(no, 'A', m.group('stream'), acc=acc))
            tr.version = tr.version or 'v2'
            continue
        m = RE_V1_ACCESS.match(s)
        if m:
            tr.lines.append(_v1_access(no, m))
            tr.version = tr.version or 'v1'
            continue
        m = RE_V1_EVENT.match(s)
        if m and (tr.version == 'v1' or tr.version is None):
            ev = m.group('event')
            tr.lines.append(Line(no, 'S', 'pci' if ev == 'reset' else 'model', ev,
                                 parse_toks(m.group('rest'))))
            continue
        m = RE_V2_EVENT.match(s)
        if m:
            cls = m.group('cls')
            if cls == 'E':                  # spec text says "E iatu-commit": alias of S
                cls = 'S'
            tr.lines.append(Line(no, cls, m.group('stream'), m.group('event'),
                                 parse_toks(m.group('rest'))))
            tr.version = tr.version or 'v2'
            continue
        tr.bad.append((no, s))
    return tr


def parse_file(path):
    with open(path, encoding='latin-1') as f:
        tr = parse_text(f.readlines(), path)
    tr.name = path
    return tr


# --------------------------------------------------------- v1 / stub-phase BAR line conversion

def classify_bar(bar, off):
    """(stream, space, space offset, sym) of a raw BAR access, as the v2 writer names it."""
    if bar == 0:
        if HDMA_BASE <= off < HDMA_END:
            return 'hdma', 'hdma', off - HDMA_BASE, None
        if IATU_BASE <= off < IATU_END:
            o = off - IATU_BASE
            n, r = divmod(o, IATU_STRIDE)
            ib = r >= IATU_IB
            roff = r - IATU_IB if ib else r
            name = ATU_REGS.get(roff) if roff % 4 == 0 else None
            sym = '%s%d.%s' % ('ib' if ib else 'ob', n, name) if name else \
                '%s%d+0x%x' % ('ib' if ib else 'ob', n, roff)
            return 'iatu', 'iatu', o, sym
        if MBX_BASE <= off < MBX_END:
            return _mbox('mbx', off - MBX_BASE)
        return 'dbi', 'dbi', off, None
    if bar == 2:
        page, rel = divmod(off, 0x1000)
        if page in BAR2_PAGES:
            return _mbox(BAR2_PAGES[page], rel)
        return 'iatu', 'bar2', off, None
    if bar == 4:
        for base, size, space, stream in BAR4_IO:
            if base <= off < base + size:
                rel = off - base
                sym = None
                if space == 'cpuss':
                    sym = CPUSS_SYMS.get(rel)
                elif space == 'rsc':
                    sym = rsc_field_sym(rel, 1)
                return stream, space, rel, sym
        return 'iatu', 'bar4', off, None
    return 'model', 'bar%d' % bar, off, None


def _mbox(space, rel):
    dom = MBOX_SPACES[space][0]
    c, roff = divmod(rel, 0x40)
    sym = 'c%d.%s' % (c, CHAN_REGS[roff // 4]) if roff % 4 == 0 else 'c%d+0x%x' % (c, roff)
    return 'ipc.d%dc%d' % (dom, c), space, rel, sym


def rsc_field_sym(off, size):
    names = []
    for fo, fs, fn in RSC_FIELDS:
        if off + size <= fo or off >= fo + fs:
            continue
        if not names and off > fo:
            names.append('%s+0x%x' % (fn, off - fo))
        else:
            names.append(fn)
    return ','.join(names) or None


def _v1_access(no, m):
    region, off = m.group('region'), int(m.group('off'), 16)
    acc = {'rw': m.group('rw'), 'size': int(m.group('size')), 'val': int(m.group('val'), 16),
           'count': 1}
    if region == 'cfg':
        acc.update(space='cfg', off=off)
        return Line(no, 'A', 'cfg', acc=acc)
    bm = re.match(r'^bar(\d)$', region)
    if not bm:
        acc.update(space=region, off=off)
        return Line(no, 'A', 'model', acc=acc)
    stream, space, soff, sym = classify_bar(int(bm.group(1)), off)
    acc.update(space=space, off=soff, sym=sym, v1bar=(int(bm.group(1)), off))
    return Line(no, 'A', stream, acc=acc)


def convert_stub_lines(tr):
    """v2 stub-phase 'A barN R|W barN+0x..' lines -> proper spaces (same rules as v1)."""
    for ln in tr.lines:
        if ln.cls != 'A':
            continue
        a = ln.acc
        bm = re.match(r'^bar(\d)$', a['space'])
        if bm and ln.stream == a['space']:
            bar = int(bm.group(1))
            stream, space, soff, sym = classify_bar(bar, a['off'])
            a['v1bar'] = (bar, a['off'])
            ln.stream = stream
            a.update(space=space, off=soff)
            a['sym'] = a.get('sym') or sym


class IatuSim(object):
    """Reconstructs iatu-commit / iatu-ready from raw iATU writes (device-spec 3.3) for v1 and
    stub-phase transcripts, which have no decoded iATU events. BAR addresses come from the raw
    config-space writes when present (v1 transcript-config=on)."""

    def __init__(self):
        self.regs = {}
        self.win = {}
        self.cfg = {}
        self.ready = False

    def cfg_write(self, off, size, val):
        for i in range(size):
            self.cfg[off + i] = (val >> (8 * i)) & 0xff

    def _cfg32(self, off):
        return sum(self.cfg.get(off + i, 0) << (8 * i) for i in range(4))

    def bar_addr(self, bar):
        reg = 0x10 + 4 * bar
        if not any((reg + i) in self.cfg for i in range(8)):
            return None
        lo, hi = self._cfg32(reg), self._cfg32(reg + 4)
        addr = ((hi << 32) | lo) & ~0xf
        if lo == 0xffffffff or hi == 0xffffffff or addr == 0 or addr & (BAR_SIZE[bar] - 1):
            return None                         # sizing pattern / unassigned
        return addr

    def bus_sym(self, addr):
        for bar in (0, 2, 4):
            b = self.bar_addr(bar)
            if b is not None and b <= addr < b + BAR_SIZE[bar]:
                return 'bar%d' % bar if addr == b else 'bar%d+0x%x' % (bar, addr - b)
        return '0x%x' % addr

    def _r32(self, off):
        return self.regs.get(off, 0)

    def _eval(self, n):
        ib = IATU_BASE + n * IATU_STRIDE + IATU_IB
        c1, c2 = self._r32(ib), self._r32(ib + 4)
        up_lim = self._r32(ib + 0x20) if c1 & (1 << 13) else self._r32(ib + 0x0c)
        base = (self._r32(ib + 0x0c) << 32) | self._r32(ib + 0x08)
        limit = (up_lim << 32) | self._r32(ib + 0x10)
        target = (self._r32(ib + 0x18) << 32) | self._r32(ib + 0x14)
        if not c2 & (1 << 31):
            st = 'off'
        elif c2 & (1 << 30):
            st = 'barmatch'
        elif c1 & 0x1f:
            st = 'type'
        elif limit < base:
            st = 'bad'
        else:
            st = 'active'
        return (st, base, limit, target)

    def _ref(self, n):
        w = self.win.get(n, ('off', 0, 0, 0))
        if n >= len(IATU_REF):
            return 'extra'
        bar, boff, tgt, size = IATU_REF[n]
        ba = self.bar_addr(bar)
        if w[0] == 'active' and ba is not None and w[1] == ba + boff and w[3] == tgt and \
                w[2] - w[1] + 1 == size:
            return 'ok'
        return 'mismatch'

    def write(self, off, size, val, no):
        """BAR0 write at off; returns synthesised lines."""
        out = []
        for i in range(0, size, 4):
            o = off + i
            if o % 4:
                continue
            self.regs[o] = (val >> (8 * i)) & 0xffffffff
        if not (IATU_BASE <= off < IATU_END) or (off - IATU_BASE) % IATU_STRIDE < IATU_IB:
            return out
        n = (off - IATU_BASE) // IATU_STRIDE
        nw = self._eval(n)
        ow = self.win.get(n, ('off', 0, 0, 0))
        if nw[0] == ow[0] and (nw[0] != 'active' or nw[1:] == ow[1:]):
            self.win[n] = nw
            return out
        effective = nw[0] == 'active' or ow[0] == 'active'
        self.win[n] = nw
        if nw[0] in ('bad', 'barmatch', 'type'):
            out.append(Line(no, 'X', 'iatu', 'iatu-' + nw[0], [('r', str(n))], synth=True))
        if not effective:
            return out
        if nw[0] == 'active':
            out.append(Line(no, 'S', 'iatu', 'iatu-commit', [
                ('r', str(n)), ('en', '1'), ('base', self.bus_sym(nw[1])),
                ('limit', self.bus_sym(nw[2])), ('target', 'V:0x%x' % nw[3]),
                ('size', '0x%x' % (nw[2] - nw[1] + 1)), ('ref', self._ref(n))], synth=True))
        else:
            out.append(Line(no, 'S', 'iatu', 'iatu-commit',
                            [('r', str(n)), ('en', '0'), ('ref', 'off')], synth=True))
        ready = all(self._ref(i) == 'ok' for i in range(len(IATU_REF)))
        if ready and not self.ready:
            active = sum(1 for w in self.win.values() if w[0] == 'active')
            out.append(Line(no, 'S', 'iatu', 'iatu-ready', [('n', str(active))], synth=True))
        self.ready = ready
        return out


def reconstruct_iatu(tr):
    """Adds synthesised iATU events when the transcript has raw BAR0 iATU writes but no decoded
    iatu-commit lines (v1, stub phase)."""
    if any(ln.cls != 'A' and ln.event == 'iatu-commit' for ln in tr.lines):
        return 0
    sim, out, n = IatuSim(), [], 0
    for ln in tr.lines:
        out.append(ln)
        if ln.cls != 'A' or ln.acc['rw'] != 'W':
            continue
        a = ln.acc
        if a['space'] == 'cfg':
            sim.cfg_write(a['off'], a['size'], a['val'])
        elif 'v1bar' in a and a['v1bar'][0] == 0:
            extra = sim.write(a['v1bar'][1], a['size'], a['val'], ln.no)
            out.extend(extra)
            n += len(extra)
    tr.lines = out
    return n


# message ids whose words carry AP DMA addresses (N15): msg_id -> (lo word, symbol)
ADDR_WORDS = {0x2223130a: (2, 'ap:ipcbuf'), 0x22231308: (1, 'ap:lqbuf')}


def reconstruct_ipc(tr):
    """Decodes register-mode AP->V doorbells (device-spec 5.3) from raw mailbox accesses into
    ipc-tx events, as the v2 writer does, for transcripts without decoded ipc events (v1, stub
    phase). Words: DRs written since the previous doorbell (N9); address words symbolised (N15)."""
    if any(ln.cls != 'A' and ln.event in ('ipc-tx', 'ipc-rx') for ln in tr.lines):
        return 0
    drs, out, n = {}, [], 0
    for ln in tr.lines:
        out.append(ln)
        if ln.cls != 'A' or ln.acc['rw'] != 'W' or ln.acc['space'] not in MBOX_SPACES:
            continue
        a = ln.acc
        dom, nchan = MBOX_SPACES[a['space']]
        c, roff = divmod(a['off'], 0x40)
        if c >= nchan or a['size'] != 4 or roff % 4:
            continue
        reg = CHAN_REGS[roff // 4]
        key = (dom, c)
        if reg.startswith('DR'):
            drs.setdefault(key, {})[int(reg[2:])] = a['val']
            continue
        if reg != 'SEND':
            continue
        if dom == 4:
            if a['val'] == 2:
                out.append(Line(ln.no, 'S', 'ipc.d4c%d' % c, 'ipc-ack',
                                [('d', '4'), ('c', str(c)), ('spurious', '1')], synth=True))
                n += 1
            continue
        if a['val'] != 1:
            drs.pop(key, None) if a['val'] == 0 else None
            continue
        written = drs.pop(key, {})
        words = [written.get(i, 0) for i in range(max(written) + 1)] if written else [0]
        wid = words[0]
        fmt = ['0x%x' % w for w in words]
        if wid in ADDR_WORDS and len(words) > ADDR_WORDS[wid][0] + 1:
            lo, sym = ADDR_WORDS[wid]
            fmt[lo], fmt[lo + 1] = sym + '.lo', sym + '.hi'
        stream = 'ipc.d2c0' if (dom, c) == (2, 0) else 'lipc.0x%08x' % wid
        out.append(Line(ln.no, 'S', stream, 'ipc-tx',
                        [('d', str(dom)), ('c', str(c)), ('mode', 'reg'), ('n', str(len(words))),
                         ('w', '[' + ','.join(fmt) + ']')], synth=True))
        n += 1
    tr.lines = out
    return n


# ----------------------------------------------------------------------------- normalisation

class Rec(object):
    """A canonical record: stream + class + event + tokens; src = source line number."""
    __slots__ = ('stream', 'cls', 'event', 'toks', 'src', '_text')

    def __init__(self, stream, cls, event, toks, src):
        self.stream, self.cls, self.event, self.toks, self.src = stream, cls, event, toks, src
        self._text = None

    def text(self):
        if self._text is None:
            self._text = '%s %s%s' % (self.cls, self.event, fmt_toks(self.toks))
        return self._text

    def full(self):
        return '%s %s' % (self.stream, self.text())

    def drop_keys(self, keys):
        self.toks = [(k, v) for k, v in self.toks if k is None or k not in keys]
        self._text = None


class Norm(object):
    def __init__(self, name, mode):
        self.name, self.mode = name, mode
        self.version = None
        self.records = []           # semantic: Rec; raw: Rec with event = full body
        self.xrecords = []          # class X (semantic: compared separately as a set)
        self.regrecords = []        # regs.<space> summary when --regs info (not compared)
        self.info = Counter()       # not compared
        self.a55_paths = []
        self.cut = None             # (source line, text) or None
        self.cut_found = False
        self.nlines = 0
        self.bad = []
        self.windows = {}           # N10: active iATU windows (from iatu-commit)
        self.counts = Counter()     # N12 event counts (compared by tdiff, P3 fix V4)
        self.cycles = 0             # link cycles (S pci link state=up) in the window

    def streams(self):
        d = OrderedDict()
        for r in self.records:
            d.setdefault(r.stream, []).append(r)
        return d


def find_cut(lines, cut_word=DEFAULT_CUT_RE, cut_args=DEFAULT_CUT_ARGS):
    """index of the N17 marker line (S hook hook cmd=echo args=__END__) or None"""
    wre = re.compile(cut_word)
    for i, ln in enumerate(lines):
        if ln.cls == 'S' and ln.stream == 'hook' and ln.event == 'hook' and \
                wre.match(ln.get('cmd', '') or '') and ln.get('args') == cut_args:
            return i
    return None


def strip_trailing_zero_words(w):
    """'[0x1,0x0,0x0]' -> '[0x1]' (N9 extension, docs/transcript-v2.md)"""
    if not (w.startswith('[') and w.endswith(']')):
        return w
    parts = w[1:-1].split(',') if w[1:-1] else []
    while len(parts) > 1 and parts[-1] in ('0x0', '0', '0x00000000'):
        parts.pop()
    return '[' + ','.join(parts) + ']'


def le_bytes_to_int(state, off, size):
    v = 0
    for i in range(size):
        v |= state.get(off + i, 0) << (8 * i)
    return v


def store_only_reg(ln):
    """register name if ln (class A) is an access to a store-only register (N7), else None."""
    a = ln.acc
    sp, sym = a['space'], a.get('sym') or ''
    if sp in ('dbi', 'hdma'):
        return sym or '+0x%x' % a['off']
    if sp == 'iatu':
        if sym.startswith('ob'):
            return sym
        return None
    if sp in MBOX_SPACES:
        m = re.match(r'^c(\d+)[.+](.*)$', sym)
        if not m:
            return sym or '+0x%x' % a['off']
        c, reg = int(m.group(1)), m.group(2)
        if c < MBOX_SPACES[sp][1] and reg in DECODED_CHAN_REGS:
            return None
        return sym
    if sp == 'cpuss':
        if sym in ('SUSPEND', 'RESUME') or a['off'] in CPUSS_SYMS:
            return None
        return sym or '+0x%x' % a['off']
    return None


def normalize(tr, mode='semantic', keep_cfg=False, include_b=False, include_mask=False,
              cut=True, ape='stream', allow=None, regs=None):
    """tr: Transcript (parse_file). mode: semantic | raw | strict. allow: optional object with
    .field_keys(stream, event) -> set (tdiff allow-list 'field' entries). regs: 'info' |
    'compare' | None (= info for semantic, compare for strict)."""
    nm = Norm(tr.name, mode)
    nm.version = tr.version or 'unknown'
    nm.bad = list(tr.bad)
    convert_stub_lines(tr)
    nm.info['iatu-synthesised'] = reconstruct_iatu(tr)
    nm.info['ipc-synthesised'] = reconstruct_ipc(tr)
    lines = tr.lines
    nm.nlines = tr.nraw
    ci = find_cut(lines) if cut else None
    if ci is not None:
        nm.cut_found = True
        nm.cut = (lines[ci].no, lines[ci].body())
        nm.info['cut-dropped-lines'] = len(lines) - ci
        lines = lines[:ci]
    if mode == 'raw':
        return _normalize_raw(nm, lines, keep_cfg, include_b, include_mask)
    if regs is None:
        regs = 'compare' if mode == 'strict' else 'info'
    return _normalize_semantic(nm, lines, mode == 'strict', keep_cfg, include_b, include_mask,
                               ape, allow, regs == 'info')


def _normalize_raw(nm, lines, keep_cfg, include_b, include_mask):
    for ln in lines:
        if ln.cls == 'A' and ln.acc['space'] == 'cfg' and not keep_cfg:
            nm.info['N7 cfg access'] += 1
            continue
        if ln.synth:
            nm.info['synthesised (not in raw)'] += 1
            continue
        body = ln.body()
        # raw records: event = body without class, to keep one shape
        nm.records.append(Rec(ln.stream, ln.cls, body.split(' ', 1)[1], [], ln.no))
    return nm


def _normalize_semantic(nm, lines, strict, keep_cfg, include_b, include_mask, ape, allow,
                        regs_info=False):
    info = nm.info
    have_ipc_events = any(ln.cls != 'A' and ln.event in ('ipc-tx', 'ipc-rx') for ln in lines)

    # ---- pass 1: register-before-use lookahead (N3/N15) and AP endpoint numbers (N4) ----
    sym_map = {}            # (cycle, raw AP address) -> 'ap:...'
    ape_raw = {}            # raw AP endpoint address -> model's global k
    cycle, rstate = 0, {}
    for ln in lines:
        if ln.cls == 'S' and ln.stream == 'pci' and ln.event == 'link' and ln.get('state') == 'up':
            cycle += 1
        if ln.cls == 'S' and ln.event == 'rsc-publish':
            rstate = {}
        if ln.cls == 'A':
            a = ln.acc
            if a['space'] == 'rsc' and a['rw'] == 'W':
                for i in range(a['size']):
                    rstate[a['off'] + i] = (a['val'] >> (8 * i)) & 0xff
            sv = a.get('symval') or ''
            if sv.startswith('ap:') and a['size'] == 8 and a['val']:
                sym_map[(cycle, a['val'])] = canon_ap_sym(sv)
            continue
        if ln.event == 'vq-setup':
            q, ring = ln.get('q'), ln.get('ring') or ''
            if q in ('0', '1') and ring.startswith('ap:'):
                raw = le_bytes_to_int(rstate, 0x180 + 0x20 * int(q), 8)
                if raw:
                    sym_map.setdefault((cycle, raw), canon_ap_sym(ring))
        elif ln.event == 'vdev-ready':
            bufs = ln.get('bufs') or ''
            raw = le_bytes_to_int(rstate, 0x1c0, 8)
            if bufs.startswith('ap:') and raw:
                sym_map.setdefault((cycle, raw), canon_ap_sym(bufs))
        rawv = ln.get('raw')
        if rawv:
            ks = {int(k) for k in RE_APE.findall(fmt_toks(ln.toks)) if k != '0'}
            if len(ks) == 1:
                try:
                    ape_raw.setdefault(int(rawv, 16), ks.pop())
                except ValueError:
                    pass
    next_ape = [max(ape_raw.values()) + 1 if ape_raw else 1]

    def ape_of_raw(raw):
        if raw == 0:
            return 0
        if raw not in ape_raw:
            ape_raw[raw] = next_ape[0]
            next_ape[0] += 1
        return ape_raw[raw]

    # ---- pass 2: per-line transformation ----
    recs, xrecs = [], []
    regset = OrderedDict()      # (space) -> OrderedDict(reg -> Counter(W, R))
    rsc_state, rsc_written = {}, set()
    cycle = 0
    seq_base = {}               # AP endpoint k -> [epoch base, last a2v seqno] (N5)
    a55_retries = [0]
    ts = {'src': {}, 'last': None, 'args': {}, 'pending': None}     # N19 state
    h6 = {'tag': None, 'unord': False, 'sc': [], 'msi': {}, 'msi_seen': {}, 'llp': {},
          'bases': hdma_bar_bases(lines)}                               # N20
    for ln in lines:
        if ln.cls == 'S' and ln.stream == 'pci' and ln.event == 'link' and ln.get('state') == 'up':
            cycle += 1
        if ln.cls == 'B' and not include_b:
            info['N7 class B'] += 1
            continue
        if ln.stream == 'pci.mask' and not include_mask:
            info['N7 msi-mask'] += 1
            continue
        if ln.cls == 'A':
            if ln.acc['space'] == 'hdma':
                _hdma_access(nm, ln, recs, h6, info)        # N20
            else:
                _semantic_access(nm, ln, recs, regset, rsc_state, rsc_written, sym_map, cycle,
                                 keep_cfg, have_ipc_events)
            continue
        _hdma_mark(ln, h6, info)                            # N20 e
        if ln.cls == 'X':
            if ln.stream == 'hdma':
                st, tk = _hdma_event(nm, ln, list(ln.toks), h6, info)
                r = Rec(st, 'X', ln.event, tk, ln.no)
                r.drop_keys(X_DROP_KEYS['*'] | X_DROP_KEYS.get(ln.event, set()))
                recs.append(r)      # ordered with the transfers, not a set
                continue
            r = Rec(ln.stream, 'X', ln.event, list(ln.toks), ln.no)
            r.drop_keys(X_DROP_KEYS['*'] | X_DROP_KEYS.get(ln.event, set()))
            xrecs.append(r)
            continue
        ev = ln.event
        if ev == 'link' and ln.stream == 'pci' and ln.get('state') == 'up':
            nm.cycles += 1
        # N20: the completion / abort MSI of a transfer is 1:1 with it (b6-hdma-spec 2.5: a
        # completion must not be lost), so it stays a record of its channel's stream instead of
        # being counted (N12).  The 'D pci msi' that carries it is counted; inside an unordered
        # scenario its vector names the channel, which is masked, so it is counted without it.
        if ev == 'msi' and ln.stream == 'hdma':
            h6['msi_v'] = ln.get('v')
            stream, toks = _hdma_event(nm, ln, list(ln.toks), h6, info)
            recs.append(Rec(stream, ln.cls, ev, toks, ln.no))
            continue
        if ev == 'msi' and ln.stream == 'pci' and h6['unord'] and \
                ln.get('v') is not None and ln.get('v') == h6.get('msi_v'):
            info['N20 hdma MSI counted without its vector (unordered scenario)'] += 1
            nm.counts['pci msi v=* (hdma completion, unordered scenario)'] += 1
            continue
        # N12: dropped from the records, their counts are compared (P3 fix V4)
        if ev in N12_DROP_EVENTS:
            info['N12 %s' % ev] += 1
            nm.counts[_count_key(ln)] += 1
            continue
        if ev == 'ipc-tx' and ln.stream.startswith('ipc.') and ln.get('w') in KICK_WORDS:
            info['N12 kick word (ipc-tx on the kick ring)'] += 1
            nm.counts['%s kick-word w=%s' % (ln.stream, ln.get('w'))] += 1
            continue
        if ev == 'ipc-rx' and ln.stream.startswith('ipc.') and ln.get('w') in NOTIFY_WORDS:
            info['N12 notify word (ipc-rx on (4,0))'] += 1
            nm.counts['%s notify-word w=%s' % (ln.stream, ln.get('w'))] += 1
            continue
        if ev == 'a55' and ln.get('state') == 'msi-retry':
            # spec 8.5 rule 4: an MSI 11 re-send without a new ring element; N13 names it as
            # absorbed, a lone retry is not 'consecutive identical' -> handled like N12 msi
            info['N12/N13 a55 msi-retry'] += 1
            a55_retries[0] += 1         # its MSI 11 re-send is not counted (N13 retry)
            continue
        if ev == 'rsc-publish':
            rsc_state.clear()
            rsc_written.clear()
        if ev == 'a55' and ln.get('state') == 'sent':
            nm.a55_paths.append(ln.get('path') or '?')
        toks = list(ln.toks)
        if ev in ('ipc-tx', 'ipc-rx'):
            toks = [(k, strip_trailing_zero_words(v) if k == 'w' else v) for k, v in toks]
        if ev == 'rpmsg':
            toks = _rpmsg_tokens(toks, seq_base, ape_of_raw, info)
        toks = _tsync_tokens(ln, toks, ts, info)                     # N19
        stream = ln.stream
        if stream == 'hdma':
            stream, toks = _hdma_event(nm, ln, toks, h6, info)       # N20
            if ev in ('done', 'elem-zero'):      # N20 f: element count not compared
                toks = [(k, v) for k, v in toks if k != 'n']
                info['N20 hdma element count dropped (done)'] += 1
        r = Rec(stream, ln.cls, ev, toks, ln.no)
        drop = set(SEM_DROP_KEYS['*']) | SEM_DROP_KEYS.get(ev, set())
        if strict:
            drop -= STRICT_KEEP_KEYS
        if allow is not None:
            drop |= allow.field_keys(ln.stream, ev)
        r.drop_keys(drop)
        if ev == 'iatu-commit':
            _iatu_commit(nm, r)
            continue
        if ev == 'iatu-ready':
            recs.append(r)
            for n in sorted(nm.windows):
                recs.append(Rec('iatu', 'S', 'win', [('r', str(n))] + nm.windows[n], ln.no))
            continue
        if ev == 'reset' and ln.stream == 'pci':
            nm.windows.clear()          # QEMU reset clears the iATU register file
        recs.append(r)

    # N13: an a55 msi-retry re-sends MSI 11 without a new ring element; those MSIs are retries
    # and not part of the compared count (each retry record is followed by its MSI)
    if a55_retries[0]:
        k = 'pci msi v=11'
        nm.counts[k] = max(0, nm.counts.get(k, 0) - a55_retries[0])
        if not nm.counts[k]:
            del nm.counts[k]
        info['N13 a55 msi-retry MSIs not counted'] += a55_retries[0]

    # store-only register summary (N7): one record per register, sorted by space offset order.
    # --regs info (semantic default, P3 rule): kept visible in nm.regrecords, not compared.
    for space, regs in regset.items():
        for reg, c in regs.items():
            r = Rec('regs.' + space, 'A', 'reg',
                    [(None, reg), ('W', str(c['W'])), ('R', str(c['R']))], 0)
            if regs_info:
                nm.regrecords.append(r)
                info['N7 store-only register (regs info, not compared)'] += 1
            else:
                recs.append(r)

    # N20 c: the MSI configuration of a channel that was never used afterwards
    for (ch, d) in sorted(h6['msi']):
        _hdma_msi_snapshot(h6, ch, d, 0, recs)
    _hdma_coalesce(recs, info)                                       # N20 f
    _hdma_sort_unordered(recs, info)                                 # N20 e

    # ---- pass 3: per-stream renumbering (N4 / ap:?k) and N13 collapse ----
    if ape == 'stream':
        _renumber_per_stream(recs)
        _renumber_per_stream(xrecs)
    nm.records = _collapse(recs, info, strict)
    # X class: unique set (counts are info)
    seen = OrderedDict()
    for r in xrecs:
        key = r.full()
        if key in seen:
            info['X duplicate (set semantics)'] += 1
            continue
        seen[key] = r
    nm.xrecords = list(seen.values())
    return nm


def hdma_split(off):
    """(channel, 'wr'|'rd', register name) of an offset in the HDMA block (N20)."""
    ch, r = divmod(off, HDMA_CH_STRIDE)
    d = 'rd' if r >= HDMA_DIR_STRIDE else 'wr'
    o = r - HDMA_DIR_STRIDE if d == 'rd' else r
    return ch, d, HDMA_REGS.get(o, '+0x%02x' % o)


def hdma_bar_bases(lines):
    """N20 b: {bar: bus base} learned from the model's own symbolisation.

    The AP's write of the link-list pointer is logged as a plain value, while the engine record
    of the doorbell that follows prints the same pointer symbolically ('barN+0xoff') when it
    lies in one of our BARs.  One pair of the two gives the bus base of that BAR."""
    bases, last = {}, {}
    for ln in lines:
        if ln.cls == 'A' and ln.acc['space'] == 'hdma' and ln.acc['rw'] == 'W':
            ch, d, name = hdma_split(ln.acc['off'])
            if name == 'llp.lsb':
                last.setdefault((ch, d), {})['lo'] = ln.acc['val']
            elif name == 'llp.msb':
                last.setdefault((ch, d), {})['hi'] = ln.acc['val']
            continue
        if ln.cls != 'S' or ln.stream != 'hdma' or ln.event != 'start':
            continue
        m = re.match(r'^bar(\d+)\+0x([0-9a-fA-F]+)$', ln.get('llp') or '')
        if not m:
            continue
        try:
            ch, d = int(ln.get('ch'), 0), ln.get('dir')
        except (TypeError, ValueError):
            continue
        p = last.get((ch, d))
        if not p or 'lo' not in p:
            continue
        v = ((p.get('hi') or 0) << 32) | p['lo']
        base = v - int(m.group(2), 16)
        if base > 0:
            bases.setdefault(int(m.group(1)), base)
    return bases


def hdma_vaddr(val, bases):
    """N20 b: a link-list pointer as the V address it designates.

    val is what the AP wrote: either a V address or a PCIe bus address inside one of our BARs
    (which the model prints as 'barN+0xoff'); bases comes from hdma_bar_bases().  A bus address
    is translated through the reference iATU windows (device-spec 3.3)."""
    bar, off = None, val
    if isinstance(val, str):
        m = re.match(r'^bar(\d+)\+0x([0-9a-fA-F]+)$', val)
        if m:
            bar, off = int(m.group(1)), int(m.group(2), 16)
        else:
            m2 = re.match(r'^(?:V:)?0x([0-9a-fA-F]+)$', val)
            if not m2:
                return val
            bar, off = None, int(m2.group(1), 16)
    if bar is None:
        for b, base in sorted(bases.items()):
            if base <= off < base + BAR_SIZE.get(b, 0):
                bar, off = b, off - base
                break
    if bar is None:
        return 'V:0x%x' % off
    for b, bo, v, size in IATU_REF:
        if b == bar and bo <= off < bo + size:
            return 'V:0x%x' % (v + off - bo)
    return 'bar%d+0x%x' % (bar, off)


def _hdma_stream(ch, d, unord):
    return 'hdma.ch%s.%s' % ('*' if unord else ch, d)


def _hdma_msi_snapshot(h6, ch, d, no, recs):
    """N20 c: one record with the MSI configuration the engine would use now."""
    st = h6['msi'].get((ch, d))
    if st is None or h6['msi_seen'].get((ch, d)) == st:
        return
    h6['msi_seen'][(ch, d)] = dict(st)
    toks = ([] if h6['unord'] else [('ch', str(ch))]) + [('dir', d)]
    for n in HDMA_MSI_REGS:
        lo, hi = st.get(n + '.lsb'), st.get(n + '.msb')
        if n == 'msi_msgdata':
            v = st.get(n)
            if v is not None:
                toks.append(('data', '0x%x' % v))
            continue
        if lo is None and hi is None:
            continue
        toks.append((n, '0x%x' % (((hi or 0) << 32) | (lo or 0))))
    recs.append(Rec(_hdma_stream(ch, d, h6['unord']), 'S', 'msi-cfg', toks, no))


def _hdma_access(nm, ln, recs, h6, info):
    """N20: one AP access to the HDMA register block."""
    a = ln.acc
    ch, d, name = hdma_split(a['off'])
    key = (ch, d)
    cht = [] if h6['unord'] else [('ch', str(ch))]   # N20 e
    if name.split('.')[0] in HDMA_MSI_REGS:
        # compared as a snapshot (N20 c); a read of the block has no effect on the engine
        if a['rw'] == 'W':
            h6['msi'].setdefault(key, {})[name] = a['val']
        info['N20 hdma MSI configuration access (compared as a snapshot)'] += 1
        return
    if a['rw'] == 'W' and name.startswith('llp.'):
        h6['llp'].setdefault(key, {})[name] = a['val']
        if name == 'llp.lsb':            # the pointer is complete with the msb write
            info['N20 hdma llp.lsb (joined with llp.msb)'] += 1
            return
        p = h6['llp'][key]
        v = ((p.get('llp.msb') or 0) << 32) | (p.get('llp.lsb') or 0)
        recs.append(Rec(_hdma_stream(ch, d, h6['unord']), 'A', 'W',
                        cht + [('dir', d), (None, 'llp'),
                               (None, HDMA_LL_MASK if h6['unord']
                                else hdma_vaddr(v, h6['bases']))] + h6['sc'], ln.no))
        return
    if a['rw'] == 'W' and name == 'doorbell' and (a['val'] & 1):
        _hdma_msi_snapshot(h6, ch, d, ln.no, recs)
    recs.append(Rec(_hdma_stream(ch, d, h6['unord']), 'A', a['rw'],
                    cht + [('dir', d), (None, name),
                           (None, '0x%0*x' % (a['size'] * 2, a['val']))] + h6['sc'], ln.no))


def _hdma_event(nm, ln, toks, h6, info):
    """N20: an engine record (S/D/X hdma ...) -> (stream, tokens)."""
    d = dict((k, v) for k, v in toks if k)
    try:
        ch = int(d.get('ch', ''), 0)
    except ValueError:
        ch = '?'
    dr = d.get('dir', '?')
    out = []
    for k, v in toks:
        if k in ('v', 'data') and h6['unord'] and ln.event == 'msi':
            # the vector names the channel, which is masked in an unordered scenario
            info['N20 hdma MSI vector masked (unordered scenario)'] += 1
            continue
        if k == 'i':            # N20 f: element index (split-dependent)
            info['N20 hdma element index dropped'] += 1
            continue
        if k == 'ch' and h6['unord']:
            info['N20 hdma channel masked (unordered scenario)'] += 1
            continue
        if k == 'llp':
            # in an unordered scenario the list region identifies the channel, which is masked
            v = HDMA_LL_MASK if h6['unord'] else hdma_vaddr(v, h6['bases'])
        elif k in ('sar', 'dar') and v.startswith('ap:'):
            v = HDMA_AP_MASK
            info['N20 hdma AP-side element address masked'] += 1
        out.append((k, v))
    return _hdma_stream(ch, dr, h6['unord']), out + h6['sc']


def _hdma_mark(ln, h6, info):
    """N20 e: 'echo b6:<tag>' through sim_ctl starts a scenario."""
    if ln.cls != 'S' or ln.stream != 'hook' or ln.event != 'hook':
        return
    if (ln.get('cmd') or '') != 'echo':
        return
    args = _unescape(ln.get('args') or '')
    if not args.startswith(HDMA_B6_MARK):
        return
    tag = args[len(HDMA_B6_MARK):]
    h6['unord'] = tag.startswith('~')
    h6['tag'] = tag.lstrip('~')
    h6['sc'] = [('sc', h6['tag'])] if h6['tag'] else []
    info['N20 hdma scenario marker'] += 1


def _hdma_coalesce(recs, info):
    """N20 f: join consecutive data elements with contiguous Vivian-side ranges."""
    def vkey(r):
        if r.cls != 'D' or r.event != 'xfer' or not r.stream.startswith('hdma.'):
            return None
        d = dict((k, v) for k, v in r.toks if k)
        side = 'dar' if (d.get('dar') or '').startswith('V:') else \
               ('sar' if (d.get('sar') or '').startswith('V:') else None)
        if side is None or 'sz' not in d:
            return None
        try:
            return side, int(d[side][2:], 16), int(d['sz'], 16), d
        except ValueError:
            return None

    out, i = [], 0
    while i < len(recs):
        k = vkey(recs[i])
        if k is None:
            out.append(recs[i])
            i += 1
            continue
        side, va, total, d = k
        j, partial = i + 1, 'partial' in d
        while j < len(recs) and recs[j].stream == recs[i].stream:
            k2 = vkey(recs[j])
            if k2 is None or k2[0] != side or k2[1] != va + total or \
                    dict(k2[3]).get('sc') != d.get('sc'):
                break
            total += k2[2]
            partial = partial or 'partial' in k2[3]
            j += 1
        toks = [('ch', d['ch'])] if 'ch' in d else []
        toks += [('dir', d.get('dir', '?')), (side, 'V:0x%x' % va), ('sz', '0x%x' % total),
                 ('cb', d.get('cb', '?'))]
        if partial:
            toks.append(('partial', '1'))
        if 'sc' in d:
            toks.append(('sc', d['sc']))
        out.append(Rec(recs[i].stream, 'D', 'xfer-run', toks, recs[i].src))
        if j > i + 1:
            info['N20 hdma contiguous elements joined'] += j - i - 1
        i = j
    recs[:] = out


def _hdma_sort_unordered(recs, info):
    """N20 e: the records of a '~' scenario are a multiset within their stream.

    Every record of a masked stream ('hdma.ch*.<dir>') with the same scenario tag is sorted by
    its canonical text, the sorted order is written back into the positions those records
    occupy. The comparison of that stream is then independent of the order in which the
    concurrent jobs happened to run, while each record itself (and their number) stays
    compared.
    """
    groups = {}
    for i, r in enumerate(recs):
        if not r.stream.startswith('hdma.ch*.'):
            continue
        groups.setdefault((r.stream, dict(r.toks).get('sc')), []).append(i)
    for key, idx in sorted(groups.items(), key=lambda kv: str(kv[0])):
        if len(idx) < 2:
            continue
        for pos, r in zip(idx, sorted((recs[i] for i in idx), key=lambda x: x.text())):
            recs[pos] = r
        info['N20 hdma records sorted as a multiset (unordered scenario)'] += len(idx)


def _unescape(v):
    return re.sub(r'%([0-9a-fA-F]{2})', lambda m: chr(int(m.group(1), 16)), v or '')


def _tsync_tokens(ln, toks, ts, info):
    """N19: mask the time-dependent values of relatively triggered time-sync pulses."""
    ev, stream = ln.event, ln.stream
    if stream == 'tsync':
        if ev == 'tsync' and ln.get('op') == 'reset':
            ts['src'].clear()
            ts['last'] = None
        elif ev == 'pulse':
            src = ln.get('src')
            try:
                ts['src'][int(ln.get('seq') or '', 16)] = src
            except ValueError:
                pass
            ts['last'] = src
            if src == 'hook':
                info['N19 tsync relative pulse (tick / vts masked)'] += 1
                return [(k, TSYNC_MASK if k in ('tick', 'vts') else v) for k, v in toks]
        return toks
    if stream == TSYNC_MSG_STREAM and ev == 'ipc-rx':
        out = []
        for k, v in toks:
            if k == 'w' and v.startswith('[') and v.endswith(']'):
                parts = v[1:-1].split(',')
                try:
                    hook = len(parts) >= 3 and ts['src'].get(int(parts[1], 16)) == 'hook'
                except ValueError:
                    hook = False
                if hook:
                    parts[2:4] = [TSYNC_MASK] * len(parts[2:4])
                    v = '[' + ','.join(parts) + ']'
                    info['N19 tsync message of a relative pulse (vts words masked)'] += 1
            out.append((k, v))
        return out
    if stream == 'hook' and ln.get('cmd') == 'tsync':
        key = ln.get('src')
        if ev == 'hook':
            ts['args'][key] = _unescape(ln.get('args')).split()
            return toks
        if ev != 'hook-done':
            return toks
        args = ts['args'].pop(key, [])
        reply = _unescape(ln.get('reply')).split(' ')
        keep = None                 # indices of the reply words that stay
        if reply[:1] == ['ok'] and args:
            if args[0] == 'pulse' and len(reply) == 3:
                keep = (0, 1)
            elif args[0] == 'now' and len(reply) == 2:
                keep = (0,)
            elif args[0] in ('get', 'last') and len(reply) == 5:
                try:
                    src = ts['src'].get(int(reply[1]))
                except ValueError:
                    src = None
                if src == 'hook':
                    keep = (0, 1, 4)
        if keep is None:
            return toks
        masked = ' '.join(w if i in keep else TSYNC_MASK for i, w in enumerate(reply))
        info['N19 tsync hook reply (time-dependent words masked)'] += 1
        if key == 'simctl':
            ts['pending'] = (' '.join(reply), masked)
        return [(k, masked.replace(' ', '%20') if k == 'reply' else v) for k, v in toks
                if k != 'len']
    if ev == 'rpmsg' and ts['pending'] and ln.get('dir') == 'v2a':
        orig, masked = ts['pending']
        data = ln.get('data') or ''
        # the reply frame of the masked hook: 8-byte LiteRPC header + the reply text
        if data[16:].lower() == orig.encode('latin-1').hex():
            ts['pending'] = None
            info['N19 sim_ctl reply frame of a masked tsync hook'] += 1
            out = []
            for k, v in toks:
                if k == 'data':
                    v = v[:16] + '{' + masked.replace(' ', '_') + '}'
                elif k == 'len':
                    v = TSYNC_MASK
                out.append((k, v))
            return out
    return toks


def _count_key(ln):
    """N12 count key: stream + event + the qualifiers that identify the event kind."""
    ev = ln.event
    if ev == 'msi':
        if ln.get('pending'):
            return '%s msi v=%s pending' % (ln.stream, ln.get('v'))
        if any(k is None and v == 'deferred-drop' for k, v in ln.toks):
            return '%s msi v=%s dropped' % (ln.stream, ln.get('v'))
        return '%s msi v=%s' % (ln.stream, ln.get('v'))      # delivered (direct or deferred)
    if ev == 'ipc-ack':
        return '%s ipc-ack%s' % (ln.stream, ' spurious' if ln.get('spurious') else '')
    if ev in ('kick', 'notify', 'vq-used'):
        return '%s %s q=%s' % (ln.stream, ev, ln.get('q'))
    return '%s %s' % (ln.stream, ev)


def _iatu_commit(nm, r):
    win = nm.windows
    d = dict((k, v) for k, v in r.toks if k)
    try:
        n = int(d.get('r', '-1'))
    except ValueError:
        n = -1
    if d.get('en') == '1':
        win[n] = [(k, v) for k, v in r.toks if k not in (None, 'r', 'en')]
    else:
        win.pop(n, None)
    nm.info['N10 iatu-commit (folded into snapshots)'] += 1


def canon_ap_sym(s):
    """'ap:rpmsgbuf[0]' -> 'ap:rpmsgbuf' (a slot-0 base address is the symbol itself)."""
    return re.sub(r'\[0\]$', '', s)


def _semantic_access(nm, ln, recs, regset, rsc_state, rsc_written, sym_map, cycle, keep_cfg,
                     have_ipc_events):
    info, a = nm.info, ln.acc
    sp = a['space']
    if sp == 'cfg':
        if keep_cfg:
            recs.append(Rec('cfg', 'A', a['rw'], [(None, '%s+0x%x' % (sp, a['off'])),
                                                  (None, str(a['size'])),
                                                  (None, '0x%0*x' % (a['size'] * 2, a['val']))],
                            ln.no))
        else:
            info['N7 cfg access'] += 1
        return
    if a['count'] > 1:
        info['N6 coalesced reads (xN dropped)'] += 1
    if sp == 'rsc':
        if a['rw'] == 'R':
            info['N10 rsc read (dropped)'] += 1
            return
        for i in range(a['size']):
            rsc_state[a['off'] + i] = (a['val'] >> (8 * i)) & 0xff
            rsc_written.add(a['off'] + i)
        if a['off'] <= RSC_STATUS < a['off'] + a['size']:
            recs.append(_rsc_snapshot(rsc_state, rsc_written, sym_map, cycle, ln.no))
        else:
            info['N10 rsc field write (folded into snapshots)'] += 1
        return
    if sp == 'lqtbl':
        info['lqtbl %s (decoded by lq events)' % ('write' if a['rw'] == 'W' else 'read')] += 1
        return
    if sp in ('bar2', 'bar4') or (sp == 'iatu' and (a.get('sym') or '').startswith('ib')):
        info['N10 iATU inbound / miss access (snapshot / X)' if sp == 'iatu' else
             'unmapped BAR access (RAM or iATU miss)'] += 1
        return
    reg = store_only_reg(ln)
    if reg is not None:
        d = regset.setdefault(sp, OrderedDict()).setdefault(reg, Counter())
        d[a['rw']] += 1
        info['N7 store-only access (summarised)'] += 1
        return
    if sp in MBOX_SPACES and have_ipc_events:
        info['N10 mailbox SEND/DR access (decoded messages compared)'] += 1
        return
    # kept semantic accesses: CPUSS SUSPEND/RESUME, v1 mailbox traffic, unknown spaces
    toks = [(None, '%s+0x%x' % (sp, a['off'])), (None, str(a['size'])),
            (None, '0x%0*x' % (a['size'] * 2, a['val']))]
    if a.get('sym'):
        toks.append(('sym', a['sym']))
    if a.get('symval'):
        toks.append(('val', a['symval']))
    recs.append(Rec(ln.stream, 'A', a['rw'], toks, ln.no))


def _rsc_snapshot(state, written, sym_map, cycle, no):
    toks = [('status', '0x%x' % state.get(RSC_STATUS, 0))]
    for fo, fs, fn in RSC_FIELDS:
        if fo == RSC_STATUS or not any((fo + i) in written for i in range(fs)):
            continue
        if fn.endswith('.name'):
            raw = bytes(state.get(fo + i, 0) for i in range(fs)).split(b'\0')[0]
            toks.append((fn, raw.decode('latin-1').replace(' ', '%20') or '""'))
            continue
        v = le_bytes_to_int(state, fo, fs)
        if fn in RSC_DMA_FIELDS and v:
            s = sym_map.get((cycle, v))
            if s is None:
                s = next((sv for (c, rv), sv in sorted(sym_map.items()) if rv == v), None)
            toks.append((fn, s if s else 'ap:?R%x' % v))
        else:
            toks.append((fn, '0x%x' % v))
    return Rec('rsc', 'S', 'rsc-fields', toks, no)


def _rpmsg_tokens(toks, seq_base, ape_of_raw, info):
    d = dict((k, v) for k, v in toks if k)
    data = d.get('data')
    if data is None:
        return toks
    # AP endpoint of this message
    side = d.get('src') if d.get('dir') == 'a2v' else d.get('dst')
    m = RE_APE.match(side or '')
    out = []
    seqtok = None
    if data and len(data) >= 2 and re.match(r'^[0-9a-fA-F]+$', data):
        s = int(data[:2], 16)
        if m:
            # N5 per (AP address, epoch): a2v seqnos of one client advance by 1; a first frame or
            # a non-consecutive seqno (another process reusing the address, a re-seeded or
            # retransmitting endpoint) starts a new epoch with its own base (P3 fix V8). v2a
            # replies are relative to the current epoch of their AP address.
            k = int(m.group(1))
            st = seq_base.get(k)
            if d.get('dir') == 'a2v':
                if st is None or s != ((st[1] + 1) & 0xff):
                    if st is not None:
                        info['N5 seqno epoch restarted'] += 1
                    st = [s, s]
                    seq_base[k] = st
                else:
                    st[1] = s
            elif st is None:
                st = [s, s]
                seq_base[k] = st
            seqtok = ('seq', '+%d' % ((s - st[0]) & 0xff))          # N5
        newdata = '??' + data[2:]                                    # N14 seqno mask
        info['N14 seqno masked'] += 1
        # N14: AP name-service reply (src = AP address 0) carries a u32 AP endpoint address
        if d.get('dir') == 'a2v' and d.get('src') == 'ape#0' and len(data) == 24:
            addr_hex = data[16:24]
            addr = int.from_bytes(bytes.fromhex(addr_hex), 'little')
            if addr != 0xffffffff:
                newdata = newdata[:16] + '{ape#%d}' % ape_of_raw(addr)
                info['N14 AP ns reply address rewritten'] += 1
        data = newdata
    has_lsha = 'lsha' in d
    for k, v in toks:
        if k == 'data':
            out.append((k, data))
        elif k == 'sha':
            if not has_lsha:
                out.append(('sha', 'masked'))     # whole-buffer sha includes the seqno byte
                info['rpmsg sha masked (>256 bytes, seqno inside)'] += 1
        else:
            out.append((k, v))
        if k == 'len' and seqtok:
            out.append(seqtok)
            seqtok = None
    if seqtok:
        out.append(seqtok)
    return out


def _renumber_per_stream(recs):
    maps = {}
    for r in recs:
        txt_toks = []
        changed = False
        mp = maps.setdefault(r.stream, ({}, {}))
        for k, v in r.toks:
            nv = v
            if 'ape#' in v:
                def ape_sub(m, apes=mp[0]):
                    if m.group(1) == '0':
                        return 'ape#0'
                    if m.group(1) not in apes:
                        apes[m.group(1)] = len(apes) + 1
                    return 'ape#%d' % apes[m.group(1)]
                nv = RE_APE.sub(ape_sub, nv)
            if 'ap:?' in nv:
                def apq_sub(m, apq=mp[1]):
                    if m.group(1) not in apq:
                        apq[m.group(1)] = len(apq) + 1
                    return 'ap:?%d' % apq[m.group(1)]
                nv = RE_APQ.sub(apq_sub, nv)
            changed |= nv != v
            txt_toks.append((k, nv))
        if changed:
            r.toks = txt_toks
            r._text = None


def _collapse(recs, info, strict):
    """N13 (P3 fix V3): only in retry streams; consecutive identical records collapse to one
    there, and in hs/rsc also repeated blocks of up to RETRY_MAX_PERIOD records."""
    per = OrderedDict()
    for r in recs:
        per.setdefault(r.stream, []).append(r)
    keep = set()
    for stream, rs in per.items():
        maxp = (RETRY_MAX_PERIOD if BLOCK_STREAM_RE.match(stream) else
                1 if RETRY_STREAM_RE.match(stream) else 0)
        out = []
        for r in rs:
            out.append(r)
            changed = True
            while changed:
                changed = False
                # identical consecutive register reads are one poll everywhere (N6: a poll
                # loop may be split into several coalesced runs)
                pmax = max(maxp, 1) if (r.cls == 'A' and r.event == 'R' and len(out) >= 2 and
                                        out[-2].cls == 'A' and out[-2].event == 'R') else maxp
                for p in range(1, pmax + 1):
                    if len(out) >= 2 * p and \
                            [x.text() for x in out[-p:]] == [x.text() for x in out[-2 * p:-p]]:
                        del out[-p:]
                        info['N13 collapsed repeat%s' % (' (block)' if p > 1 else '')] += p
                        changed = True
                        break
        keep.update(id(r) for r in out)
    return [r for r in recs if id(r) in keep]


# ------------------------------------------------------------------------------------- output

def select(nm, streams=None, classes=None):
    def ok(r):
        if streams and not any(fnmatch.fnmatchcase(r.stream, g) for g in streams):
            return False
        if classes and r.cls not in classes:
            return False
        return True
    nm.records = [r for r in nm.records if ok(r)]
    nm.xrecords = [r for r in nm.xrecords if ok(r)]
    nm.regrecords = [r for r in nm.regrecords if ok(r)]
    if streams:
        nm.counts = Counter({k: v for k, v in nm.counts.items()
                             if any(fnmatch.fnmatchcase(k.split(' ', 1)[0], g) for g in streams)})
    return nm


def render(nm, global_order=False, info=True):
    out = ['# %s mode=%s src=%s format=%s lines=%d' % (TOOL_VERSION, nm.mode, nm.name,
                                                       nm.version, nm.nlines)]
    if nm.cut_found:
        out.append('# N17 cut at source line %d: %s' % nm.cut)
    else:
        out.append('# N17 no __END__ marker: not cut')
    if nm.mode != 'raw':
        out.append('# N16 a55 path: %s' % (','.join(nm.a55_paths) or 'none'))
    for no, s in nm.bad:
        out.append('# unparsed line %d: %s' % (no, s[:120]))
    if nm.mode == 'raw' or global_order or nm.mode == 'strict':
        for r in nm.records:
            out.append(r.full() if nm.mode != 'raw' else '%s %s' % (r.cls, r.event))
    else:
        for stream in sorted(nm.streams()):
            out.append('== %s' % stream)
            for r in nm.streams()[stream]:
                out.append(r.text())
    if info and nm.mode != 'raw':
        out.append('== X (compared as a set)')
        for r in sorted(nm.xrecords, key=lambda x: x.full()):
            out.append(r.full())
        if nm.regrecords:
            out.append('== regs (%s)' % REGS_INFO_NOTE)
            for r in nm.regrecords:
                out.append(r.full())
        if nm.counts:
            out.append('== counts (%s; link cycles %d)' % (COUNTS_NOTE, nm.cycles))
            for k in sorted(nm.counts):
                out.append('%s: %d' % (k, nm.counts[k]))
    if info:
        out.append('== info (not compared)')
        for k in sorted(nm.info):
            if nm.info[k]:
                out.append('%s: %d' % (k, nm.info[k]))
    return '\n'.join(out) + '\n'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[1],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument('--semantic', dest='mode', action='store_const', const='semantic')
    g.add_argument('--raw', dest='mode', action='store_const', const='raw')
    g.add_argument('--strict', dest='mode', action='store_const', const='strict')
    ap.add_argument('--stream', action='append', default=[])
    ap.add_argument('--cls', default='')
    ap.add_argument('--keep-cfg', action='store_true')
    ap.add_argument('--include-b', action='store_true')
    ap.add_argument('--include-mask', action='store_true')
    ap.add_argument('--no-cut', action='store_true')
    ap.add_argument('--ape', choices=('global', 'stream'), default=None)
    ap.add_argument('--global-order', action='store_true')
    ap.add_argument('--no-info', action='store_true')
    ap.add_argument('--regs', choices=('info', 'compare'), default=None)
    ap.add_argument('-o', dest='out')
    ap.add_argument('transcript')
    a = ap.parse_args(argv)
    mode = a.mode or 'semantic'
    if a.cls and not set(a.cls) <= set('ADSBX'):
        ap.error('--cls takes letters from ADSBX')
    try:
        tr = parse_file(a.transcript)
    except OSError as e:
        sys.stderr.write('tnorm: %s\n' % e)
        return 2
    if not tr.lines:
        sys.stderr.write('tnorm: %s: no parseable transcript line\n' % a.transcript)
        return 2
    nm = normalize(tr, mode, keep_cfg=a.keep_cfg, include_b=a.include_b,
                   include_mask=a.include_mask, cut=not a.no_cut,
                   ape=a.ape or ('stream' if mode != 'raw' else 'global'), regs=a.regs)
    select(nm, a.stream, a.cls)
    text = render(nm, a.global_order, not a.no_info)
    if a.out:
        with open(a.out, 'w') as f:
            f.write(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == '__main__':
    sys.exit(main())
