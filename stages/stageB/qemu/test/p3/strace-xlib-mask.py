#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""strace-xlib-mask.py - extra masking of strace.norm for the CROSS-LIBRARY comparison only
(vendor bionic literpc.so / lite_queue.so vs pico-copro, both on the same kernel), P3 owner ref-a.

The P3 pass criterion (p0-feasibility.md 8 (h)) compares the SAME userspace program across the
configurations a/b/c: there strace.norm (difftest/native/strace-norm.py) is compared unmasked,
because the three items below are constant for a given library and a kernel-caused change in
them must stay visible. Only when two DIFFERENT libraries are compared on the same kernel
(question: is pico-copro a faithful stand-in for the vendor libraries?) these library-internal
choices are masked (decision and justification: docs/p3-reference.md section 5):

  X1 openat flags: O_CLOEXEC (0x80000) is cleared everywhere (fd inheritance across exec; no
     effect on the driver); O_NONBLOCK (0x800) is cleared only together with O_DIRECTORY (0x4000)
     (glibc opendir sets it, bionic opendir does not; no effect on a directory). The access mode
     and O_NONBLOCK on device nodes are kept (they change read/ioctl semantics).
  X2 sysfs attribute reads: read(</sys/...>, data, COUNT) = RET with RET < COUNT -> COUNT 'N'
     (buffer size of the library; the kernel returns the whole attribute either way, a
     truncation would show in RET and data).
  X3 receive waits: 'ppoll([<fd> events=0x1]) = 1 [<fd> revents=0x1]' directly followed (same
     thread block) by a read on the same fd is dropped (wait-before-read strategy of the library);
     the end of a receive loop on a destroyed endpoint, 'read(<fd>, ...) = -1 EPIPE' (vendor: blocking
     read) or 'ppoll(...) = 1 [<fd> revents=0x8]' (pico-copro: POLLERR), becomes
     'WAIT(<fd>) = ENDPOINT-DESTROYED'. Both are the ABI outcomes of DESTROY
     (p0-dep-literpc-litequeue.md (C): read -> -EPIPE, poll -> EPOLLERR), each checked on its own
     by userspace/abi-tests.

  strace-xlib-mask.py IN [OUT]      (stdout when OUT is omitted; statistics on stderr)
"""
import re
import sys
from collections import Counter

O_CLOEXEC, O_DIRECTORY, O_NONBLOCK = 0x80000, 0x4000, 0x800
RE_OPEN = re.compile(r'^(openat\("[^"]*", )0x([0-9a-f]+)(\) = .*)$')
RE_SYSREAD = re.compile(r'^(read\(</sys/[^>]*>, .*, )(\d+)(\) = )(\d+)$')
RE_POLLIN = re.compile(r'^ppoll\(\[(<[^>]+>) events=0x1\]\) = 1 \[\1 revents=0x1\]$')
RE_POLLERR = re.compile(r'^ppoll\(\[(<[^>]+>) events=0x1\]\) = 1 \[\1 revents=0x8\]$')
RE_READ = re.compile(r'^read\((<[^>]+>), ')
RE_EPIPE = re.compile(r'^read\((<[^>]+>), PTR, \d+\) = -1 EPIPE$')


def mask(lines, st):
    out = []
    for i, ln in enumerate(lines):
        m = RE_OPEN.match(ln)
        if m:
            fl = int(m.group(2), 16)
            nfl = fl & ~O_CLOEXEC
            if nfl & O_DIRECTORY:
                nfl &= ~O_NONBLOCK
            if nfl != fl:
                st['X1 openat flags masked'] += 1
            out.append('%s%s%s' % (m.group(1), '%#x' % nfl if nfl else '0', m.group(3)))
            continue
        m = RE_SYSREAD.match(ln)
        if m and int(m.group(4)) < int(m.group(2)):
            st['X2 sysfs read count masked'] += 1
            out.append('%sN%s%s' % (m.group(1), m.group(3), m.group(4)))
            continue
        m = RE_POLLIN.match(ln)
        if m:
            nxt = lines[i + 1] if i + 1 < len(lines) else ''
            r = RE_READ.match(nxt)
            if r and r.group(1) == m.group(1):
                st['X3 wait-before-read ppoll dropped'] += 1
                continue
        m = RE_POLLERR.match(ln) or RE_EPIPE.match(ln)
        if m:
            st['X3 end of receive loop -> ENDPOINT-DESTROYED'] += 1
            out.append('WAIT(%s) = ENDPOINT-DESTROYED' % m.group(1))
            continue
        out.append(ln)
    return out


def main(argv):
    if len(argv) not in (2, 3):
        sys.stderr.write(__doc__)
        return 2
    lines = open(argv[1], encoding='latin-1').read().split('\n')
    if lines and lines[-1] == '':
        lines.pop()
    st = Counter()
    text = '\n'.join(mask(lines, st)) + '\n'
    if len(argv) == 3:
        open(argv[2], 'w', encoding='latin-1').write(text)
    else:
        sys.stdout.write(text)
    sys.stderr.write('strace-xlib-mask: %s: %s\n' % (
        argv[1], ', '.join('%s=%d' % kv for kv in sorted(st.items())) or 'nothing masked'))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
