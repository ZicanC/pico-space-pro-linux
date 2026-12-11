#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
strace-norm.py - normalise an strace recording of a difftest/ABI run so that the
userspace-visible kernel interaction of two configurations can be compared line by line
(docs/p0-feasibility.md section 8 (e)/(h)).

Input: strace -f -q -X raw -s 1100 -xx -o FILE -e trace=openat,ioctl,mmap,munmap,read,write,
       close,getdents64,ppoll  (the scenario payload's recorder; plain -x / no -xx also parse).
Output (stdout): one line per kept syscall, per thread (T0 = first thread seen, T1 ...):

  == T0
  openat("/dev/literpc_ctrl0", 0x80002) = FD
  ioctl(</dev/literpc_ctrl0>, 0x4088b501, PTR) = 0
  write(</dev/literpc5>, "\\x00...\\x??...", 24) = 24
  mmap(4096, 0x1, 0x1, </dev/lq>, 0x12345000) = MAP1
  ...

Rules:
  * only file descriptors opened on the copro interface are kept: /dev/literpc*, /dev/lq,
    /sys/class/literpc*, /sys/class/misc/lq*, and the AP-side test controls in debugfs
    (renamed <STALL_CTL> / <LQ_STATE_CTL>: the stock and clean-room paths differ by design);
    loader, libc, stdio, anonymous mmaps are dropped;
  * fd numbers -> <path>; openat results -> FD; mmap results -> MAPk; user pointers -> PTR;
  * LiteRPC seqno (byte 8 of every read/write buffer on /dev/literpcN) -> \\x??
    (random start, device-spec 14.3 N5/N14); "-<pid>-<tid>-clt-" in endpoint names
    -> "-PID-TID-clt-";
  * timing-dependent lines dropped: ppoll that timed out, ppoll timeout / "left" values,
    openat(/dev/literpcN) = -1 ENOENT (pico-copro retries until the asynchronous mdev node
    exists), exit/signal lines; consecutive identical lines collapse (counts not compared);
  * statistics go to stderr only, so stdout of two equivalent runs is identical.

  strace-norm.py [--interleaved] [--no-collapse] [--keep-stdio] RAW [OUT]
  strace-norm.py --self-test
"""
import re
import sys

KEEP_RE = re.compile(r'^/(dev/(literpc|lq$)|sys/class/(literpc|misc/lq)|sys/kernel/debug/'
                     r'(psl_vivian|psl_copro_testctl|psl_litequeue|copro_litequeue)/)')
CTRL_RENAME = [
    (re.compile(r'^/sys/kernel/debug/(psl_vivian|psl_copro_testctl)/stall$'), '<STALL_CTL>'),
    (re.compile(r'^/sys/kernel/debug/(psl_litequeue|copro_litequeue)/state$'), '<LQ_STATE_CTL>'),
]
EPT_DEV_RE = re.compile(r'^/dev/literpc\d+$')
PIDTID_RE = re.compile(rb'-\d+-\d+-clt-')
PTR_RE = re.compile(r'\b0x[0-9a-fA-F]{9,}\b')
LINE_RE = re.compile(r'^(\d+)\s+(.*)$')
RESUMED_RE = re.compile(r'^<\.\.\. (\w+) resumed>(.*)$')
POLLFD_RE = re.compile(r'\{fd=(-?\d+), (?:events|revents)=([^}]*)\}')


def split_call(body):
    """'name(args) = ret' -> (name, [args], ret) or None; respects quotes and brackets."""
    m = re.match(r'^(\w+)\(', body)
    if not m:
        return None
    i, depth, args, cur, inq = m.end(), 1, [], [], False
    while i < len(body):
        c = body[i]
        if inq:
            cur.append(c)
            if c == '\\' and i + 1 < len(body):
                cur.append(body[i + 1])
                i += 1
            elif c == '"':
                inq = False
        elif c == '"':
            inq = True
            cur.append(c)
        elif c in '([{':
            depth += 1
            cur.append(c)
        elif c in ')]}':
            depth -= 1
            if depth == 0:
                args.append(''.join(cur).strip())
                rest = body[i + 1:]
                rm = re.match(r'^\s*=\s*(.*)$', rest)
                if not rm:
                    return None
                return m.group(1), [a for a in args if a != ''], rm.group(1).strip()
            cur.append(c)
        elif c == ',' and depth == 1:
            args.append(''.join(cur).strip())
            cur = []
        else:
            cur.append(c)
        i += 1
    return None


def decode_str(arg):
    """strace string literal (with -x/-xx escapes) -> (bytes, truncated) or None."""
    m = re.match(r'^"(.*)"(\.\.\.)?$', arg, re.S)
    if not m:
        return None
    s, out, i = m.group(1), bytearray(), 0
    simple = {'n': 10, 't': 9, 'r': 13, 'v': 11, 'f': 12, '\\': 92, '"': 34}
    while i < len(s):
        c = s[i]
        if c == '\\' and i + 1 < len(s):
            n = s[i + 1]
            if n == 'x':
                out.append(int(s[i + 2:i + 4], 16))
                i += 4
                continue
            if n in simple:
                out.append(simple[n])
                i += 2
                continue
            om = re.match(r'[0-7]{1,3}', s[i + 1:])
            if om:
                out.append(int(om.group(0), 8))
                i += 1 + len(om.group(0))
                continue
            out.append(ord(n))
            i += 2
            continue
        out.append(ord(c))
        i += 1
    return bytes(out), bool(m.group(2))


def render(data, mask=()):
    o = []
    for k, b in enumerate(data):
        if k in mask:
            o.append('\\x??')
        elif b == 10:
            o.append('\\n')
        elif b in (34, 92):
            o.append('\\' + chr(b))
        elif 32 <= b < 127:
            o.append(chr(b))
        else:
            o.append('\\x%02x' % b)
    return '"' + ''.join(o) + '"'


def norm_path(p):
    for rx, name in CTRL_RENAME:
        if rx.match(p):
            return name
    return p


class Norm:
    def __init__(self, keep_stdio=False):
        self.fds = {0: '<stdin>', 1: '<stdout>', 2: '<stderr>'}
        self.keep_stdio = keep_stdio
        self.maps = {}
        self.nmap = 0
        self.threads = {}
        self.out = {}
        self.order = []
        self.pending = {}
        self.stats = {}

    def stat(self, k):
        self.stats[k] = self.stats.get(k, 0) + 1

    def kept_fd(self, fdarg):
        try:
            fd = int(fdarg)
        except ValueError:
            return None
        p = self.fds.get(fd)
        if p is None:
            return None
        if p in ('<stdout>', '<stderr>', '<stdin>'):
            return p if self.keep_stdio else None
        return norm_path(p) if KEEP_RE.match(p) else None

    def emit(self, pid, text):
        tid = self.threads.setdefault(pid, 'T%d' % len(self.threads))
        if tid not in self.out:
            self.out[tid] = []
        text = PTR_RE.sub('PTR', text)
        self.out[tid].append(text)
        self.order.append((tid, text))
        self.stat('kept')

    def data_arg(self, arg, path):
        d = decode_str(arg)
        if d is None:
            return PTR_RE.sub('PTR', arg)
        data, trunc = d
        data = PIDTID_RE.sub(b'-PID-TID-clt-', data)
        mask = (8,) if EPT_DEV_RE.match(path or '') and len(data) >= 9 else ()
        return render(data, mask) + ('...' if trunc else '')

    def ret_text(self, ret):
        if ret.startswith('-1 '):
            return ' '.join(ret.split()[:2])
        return ret.split(' (')[0].split()[0] if ret else ret

    def line(self, raw):
        raw = raw.rstrip('\n')
        m = LINE_RE.match(raw)
        pid, body = (m.group(1), m.group(2)) if m else ('0', raw)
        if body.startswith('+++') or body.startswith('---'):
            self.stat('dropped exit/signal')
            return
        if body.endswith('<unfinished ...>'):
            self.pending[pid] = body[:-len('<unfinished ...>')].rstrip()
            return
        rm = RESUMED_RE.match(body)
        if rm:
            pre = self.pending.pop(pid, None)
            if pre is None:
                self.stat('dropped orphan resume')
                return
            body = pre + rm.group(2) if pre.endswith('(') else pre + ' ' + rm.group(2).lstrip()
            body = re.sub(r',\s+,', ',', body)
        call = split_call(body)
        if not call:
            self.stat('dropped unparsed')
            return
        self.syscall(pid, *call)

    def syscall(self, pid, name, a, ret):
        r = self.ret_text(ret)
        if name == 'openat':
            dirfd, path = a[0], decode_str(a[1])
            path = path[0].decode('latin-1') if path else a[1]
            if dirfd not in ('-100', 'AT_FDCWD'):
                base = self.fds.get(int(dirfd), '?') if dirfd.lstrip('-').isdigit() else '?'
                path = base.rstrip('/') + '/' + path
            ok = re.match(r'^\d+$', r)
            if ok:
                self.fds[int(r)] = path
            if not KEEP_RE.match(path):
                self.stat('dropped other file')
                return
            if not ok and EPT_DEV_RE.match(path) and r.endswith('ENOENT'):
                self.stat('dropped ENOENT endpoint open (mdev timing)')
                return
            self.emit(pid, 'openat(%s, %s) = %s' % (render(norm_path(path).encode()), a[2], 'FD' if ok else r))
            return
        if name in ('read', 'write'):
            p = self.kept_fd(a[0])
            if p is None:
                self.stat('dropped other fd')
                return
            self.emit(pid, '%s(<%s>, %s, %s) = %s' % (name, p, self.data_arg(a[1], p), a[2], r))
            return
        if name == 'close':
            p = self.kept_fd(a[0])
            fd = int(a[0]) if a[0].lstrip('-').isdigit() else None
            if p is not None:
                self.emit(pid, 'close(<%s>) = %s' % (p, r))
            else:
                self.stat('dropped other fd')
            if fd is not None and fd > 2 and r == '0':
                self.fds.pop(fd, None)
            return
        if name == 'ioctl':
            p = self.kept_fd(a[0])
            if p is None:
                self.stat('dropped other fd')
                return
            arg = a[2] if len(a) > 2 else ''
            if re.match(r'^0x[0-9a-fA-F]+$', arg) and int(arg, 16) >= 0x10000:
                arg = 'PTR'
            self.emit(pid, 'ioctl(<%s>, %s, %s) = %s' % (p, a[1], arg, r))
            return
        if name == 'mmap':
            p = self.kept_fd(a[4]) if len(a) > 4 else None
            if p is None:
                self.stat('dropped mmap (anonymous/other)')
                return
            res = r
            if re.match(r'^0x[0-9a-fA-F]+$', r):
                self.nmap += 1
                res = 'MAP%d' % self.nmap
                self.maps[r.lower()] = res
            self.emit(pid, 'mmap(%s, %s, %s, <%s>, %s) = %s' % (a[1], a[2], a[3], p, a[5], res))
            return
        if name == 'munmap':
            key = a[0].lower()
            if key not in self.maps:
                self.stat('dropped munmap (other)')
                return
            self.emit(pid, 'munmap(%s, %s) = %s' % (self.maps.pop(key), a[1], r))
            return
        if name == 'getdents64':
            p = self.kept_fd(a[0])
            if p is None:
                self.stat('dropped other fd')
                return
            em = re.search(r'/\* (\d+) entries \*/', a[1])
            self.emit(pid, 'getdents64(<%s>) = %s%s' % (p, r, ' /* %s entries */' % em.group(1) if em else ''))
            return
        if name == 'ppoll':
            fds = POLLFD_RE.findall(a[0])
            kept = [(self.kept_fd(f), ev) for f, ev in fds]
            if not kept or not all(k for k, _ in kept):
                self.stat('dropped ppoll (other fd)')
                return
            if r == '0':
                self.stat('dropped ppoll timeout (timing)')
                return
            rev = ''
            rm = re.search(r'\(\[(.*?)\]', ret)
            if rm:
                rev = ' [' + ', '.join('<%s> revents=%s' % (self.kept_fd(f), ev)
                                      for f, ev in POLLFD_RE.findall(rm.group(1))) + ']'
            self.emit(pid, 'ppoll([%s]) = %s%s' % (', '.join('<%s> events=%s' % k for k in kept), r, rev))
            return
        self.stat('dropped syscall %s' % name)

    def result(self, interleaved=False, collapse=True):
        def coll(lines):
            out = []
            for ln in lines:
                if collapse and out and out[-1] == ln:
                    self.stat('collapsed repeat')
                    continue
                out.append(ln)
            return out
        if interleaved:
            return coll(['%s %s' % (t, x) for t, x in self.order])
        res = []
        for tid in sorted(self.out, key=lambda t: int(t[1:])):
            res.append('== %s' % tid)
            res.extend(coll(self.out[tid]))
        return res


def normalise(lines, interleaved=False, collapse=True, keep_stdio=False):
    n = Norm(keep_stdio)
    for ln in lines:
        n.line(ln)
    return n.result(interleaved, collapse), n.stats


def hx(s):
    b = s.encode() if isinstance(s, str) else s
    return ''.join('\\x%02x' % c for c in b)


def self_test():
    req = bytes([0, 0, 0, 0, 0x10, 4, 0, 0, 0x7e, 0, 0, 0, 0, 0, 0, 0]) + b'echo hi'
    rep = bytes([0x10, 4, 0, 0, 0x01, 4, 0, 0, 0x7e, 0, 0, 0, 0, 0, 0, 0]) + b'hi'
    raw = [
        '100   openat(-100, "%s", 0x80000) = 3' % hx('/payload/lib/libc.so.6'),
        '100   read(3, "%s", 832) = 4' % hx(b'\x7fELF'),
        '100   mmap(NULL, 8192, 0x3, 0x22, -1, 0) = 0xffff9b6f0000',
        '100   close(3) = 0',
        '100   openat(-100, "%s", 0x80002) = 3' % hx('/dev/literpc_ctrl0'),
        '100   ioctl(3, 0x4088b501, 0xffffe1234560) = 0',
        '100   openat(-100, "%s", 0x90800) = 4' % hx('/sys/class/literpc/literpc_ctrl0'),
        '100   getdents64(4, 0xaaaaf1b4e2d0 /* 5 entries */, 32768) = 160',
        '100   openat(-100, "%s", 0x80000) = 5' % hx('/sys/class/literpc/literpc_ctrl0/literpc3/ept_name'),
        '100   read(5, "%s", 135) = 59' % hx('/payload/bin/driver-native-static-123-124-clt-sim_ctl_svr-2\n'),
        '100   close(5) = 0',
        '100   close(4) = 0',
        '100   openat(-100, "%s", 0x80002) = -1 ENOENT (No such file or directory)' % hx('/dev/literpc3'),
        '100   openat(-100, "%s", 0x80002) = -1 ENOENT (No such file or directory)' % hx('/dev/literpc3'),
        '100   openat(-100, "%s", 0x80002) = 4' % hx('/dev/literpc3'),
        '100   close(3) = 0',
        '100   write(4, "%s", 23) = 23' % hx(req),
        '101   ppoll([{fd=4, events=0x1}], 1, {tv_sec=0, tv_nsec=200000000}, NULL, 8) = 0 (Timeout)',
        '100   ppoll([{fd=4, events=0x1}], 1, {tv_sec=4, tv_nsec=999000000}, NULL, 8) = 1 ([{fd=4, revents=0x1}], left {tv_sec=4, tv_nsec=1})',
        '100   read(4,  <unfinished ...>',
        '100   <... read resumed>"%s", 1016) = 18' % hx(rep),
        '100   write(1, "%s", 6) = 6' % hx('step1\n'),
        '100   openat(-100, "%s", 0x80002) = 5' % hx('/dev/lq'),
        '100   mmap(NULL, 4096, 0x1, 0x1, 5, 0x12345000) = 0xffff9b6f2000',
        '100   ioctl(5, 0x6c02, 0xffffe1234000) = 4096',
        '100   openat(-100, "%s", 0x80001) = 6' % hx('/sys/kernel/debug/copro_litequeue/state'),
        '100   write(6, "%s", 7) = 7' % hx('offline'),
        '100   close(6) = 0',
        '100   munmap(0xffff9b6f2000, 4096) = 0',
        '101   read(4, 0xffff00001000, 1016) = -1 EPIPE (Broken pipe)',
        '100   +++ exited with 0 +++',
    ]
    want = [
        '== T0',
        'openat("/dev/literpc_ctrl0", 0x80002) = FD',
        'ioctl(</dev/literpc_ctrl0>, 0x4088b501, PTR) = 0',
        'openat("/sys/class/literpc/literpc_ctrl0", 0x90800) = FD',
        'getdents64(</sys/class/literpc/literpc_ctrl0>) = 160 /* 5 entries */',
        'openat("/sys/class/literpc/literpc_ctrl0/literpc3/ept_name", 0x80000) = FD',
        'read(</sys/class/literpc/literpc_ctrl0/literpc3/ept_name>, '
        '"/payload/bin/driver-native-static-PID-TID-clt-sim_ctl_svr-2\\n", 135) = 59',
        'close(</sys/class/literpc/literpc_ctrl0/literpc3/ept_name>) = 0',
        'close(</sys/class/literpc/literpc_ctrl0>) = 0',
        'openat("/dev/literpc3", 0x80002) = FD',
        'close(</dev/literpc_ctrl0>) = 0',
        'write(</dev/literpc3>, "\\x00\\x00\\x00\\x00\\x10\\x04\\x00\\x00\\x??\\x00\\x00\\x00\\x00\\x00\\x00\\x00echo hi", 23) = 23',
        'ppoll([</dev/literpc3> events=0x1]) = 1 [</dev/literpc3> revents=0x1]',
        'read(</dev/literpc3>, "\\x10\\x04\\x00\\x00\\x01\\x04\\x00\\x00\\x??\\x00\\x00\\x00\\x00\\x00\\x00\\x00hi", 1016) = 18',
        'openat("/dev/lq", 0x80002) = FD',
        'mmap(4096, 0x1, 0x1, </dev/lq>, 0x12345000) = MAP1',
        'ioctl(</dev/lq>, 0x6c02, PTR) = 4096',
        'openat("<LQ_STATE_CTL>", 0x80001) = FD',
        'write(<<LQ_STATE_CTL>>, "offline", 7) = 7',
        'close(<<LQ_STATE_CTL>>) = 0',
        'munmap(MAP1, 4096) = 0',
        '== T1',
        'read(</dev/literpc3>, PTR, 1016) = -1 EPIPE',
    ]
    got, stats = normalise(raw)
    if got != want:
        for i in range(max(len(got), len(want))):
            g = got[i] if i < len(got) else '<none>'
            w = want[i] if i < len(want) else '<none>'
            print('%s %3d got : %s\n       want: %s' % ('  ' if g == w else '!!', i, g, w))
        print('strace-norm self-test: FAIL')
        return 1
    print('strace-norm self-test: OK (%d raw lines -> %d normalised lines; stats %s)'
          % (len(raw), len(got), ', '.join('%s=%d' % kv for kv in sorted(stats.items()))))
    return 0


def main(argv):
    opts = [a for a in argv if a.startswith('--')]
    files = [a for a in argv if not a.startswith('--')]
    if '--self-test' in opts:
        return self_test()
    if not files or '--help' in opts:
        print(__doc__.strip())
        return 2
    with open(files[0], encoding='latin-1') as f:
        lines = f.readlines()
    res, stats = normalise(lines, '--interleaved' in opts, '--no-collapse' not in opts, '--keep-stdio' in opts)
    text = '\n'.join(res) + '\n'
    if len(files) > 1:
        with open(files[1], 'w') as f:
            f.write(text)
    else:
        sys.stdout.write(text)
    sys.stderr.write('strace-norm: %d raw lines -> %d lines; %s\n' % (
        len(lines), len(res), ', '.join('%s=%d' % kv for kv in sorted(stats.items()))))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
