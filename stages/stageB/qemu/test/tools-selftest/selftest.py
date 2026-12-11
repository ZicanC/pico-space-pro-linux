#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
selftest.py - acceptance self-test of tnorm.py / tdiff.py (device-spec.md section 14.3; task P1-10).

  selftest.py [--verbose] [--case GLOB] [--tools DIR]

Every directory cases/<name>/ holds a.transcript, b.transcript and case.conf:
  desc=...                  what the pair demonstrates
  expect=equal|differ|error tdiff exit status 0 | 1 | 2
  args=...                  extra tdiff arguments (default: --semantic)
  grep=REGEX                must match a line of the tdiff output (repeatable)
  nogrep=REGEX              must not match any line (repeatable)
  allow=FILE                allow-list in the case directory (default: --no-allow)
  symmetric=0               do not also run b-vs-a (default: run both orders, same expectation)
  a=FILE / b=FILE           other file names
Then unit checks of tnorm itself (golden canonical output, CLI options, raw mode).
Output: TAP ("ok N - ..." / "not ok N - ..."), exit 0 when every check passed, 1 otherwise.
"""
import argparse
import fnmatch
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


class Tap(object):
    def __init__(self, verbose):
        self.n = 0
        self.fail = 0
        self.verbose = verbose
        self.lines = []

    def check(self, ok, name, detail=''):
        self.n += 1
        if not ok:
            self.fail += 1
        s = '%s %d - %s' % ('ok' if ok else 'not ok', self.n, name)
        print(s)
        if detail and (not ok or self.verbose):
            for d in detail.rstrip('\n').split('\n'):
                print('#   ' + d)
        sys.stdout.flush()


def run(cmd, cwd=None):
    p = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       universal_newlines=True)
    return p.returncode, p.stdout


def read_conf(path):
    conf = {'grep': [], 'nogrep': []}
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.rstrip('\n')
            if not line or line.startswith('#'):
                continue
            k, v = line.split('=', 1)
            if k in ('grep', 'nogrep'):
                conf[k].append(v)
            else:
                conf[k] = v
    return conf


EXPECT_RC = {'equal': 0, 'differ': 1, 'error': 2}


def run_case(tap, tools, cdir, name):
    conf = read_conf(os.path.join(cdir, 'case.conf'))
    expect = conf['expect']
    args = conf.get('args', '').split()
    allow = ['--allow', os.path.join(cdir, conf['allow'])] if conf.get('allow') else ['--no-allow']
    fa = os.path.join(cdir, conf.get('a', 'a.transcript'))
    fb = os.path.join(cdir, conf.get('b', 'b.transcript'))
    orders = [(fa, fb, 'a-b')]
    if conf.get('symmetric', '1') != '0' and expect != 'error':
        orders.append((fb, fa, 'b-a'))
    for x, y, tag in orders:
        rc, out = run([sys.executable, os.path.join(tools, 'tdiff.py')] + args + allow + [x, y])
        problems = []
        if rc != EXPECT_RC[expect]:
            problems.append('exit %d, expected %d (%s)' % (rc, EXPECT_RC[expect], expect))
        if tag == 'a-b':
            for g in conf['grep']:
                if not re.search(g, out, re.M):
                    problems.append('missing /%s/' % g)
            for g in conf['nogrep']:
                if re.search(g, out, re.M):
                    problems.append('unexpected /%s/' % g)
        detail = '\n'.join(problems) + ('\n--- tdiff output ---\n' + out if problems else
                                        '\n' + out if tap.verbose else '')
        tap.check(not problems, '%s [%s] %s: %s' % (name, tag, expect, conf.get('desc', '')),
                  detail)


def unit_checks(tap, tools):
    """tnorm-level checks: canonical form of the full acceptance case, CLI options."""
    tnorm = [sys.executable, os.path.join(tools, 'tnorm.py')]
    full = os.path.join(HERE, 'cases', 'e00-full-acceptance')
    golden = os.path.join(HERE, 'golden', 'e00-a.semantic')
    rc, out = run(tnorm + [os.path.join(full, 'a.transcript')])
    out = re.sub(r'^(# tnorm \S+ mode=\S+ src=)\S+', r'\1<a>', out, count=1)
    if os.environ.get('TOOLS_SELFTEST_UPDATE_GOLDEN') == '1':
        os.makedirs(os.path.dirname(golden), exist_ok=True)
        with open(golden, 'w') as f:
            f.write(out)
    try:
        want = open(golden).read()
    except OSError:
        want = None
    tap.check(rc == 0 and out == want, 'tnorm golden: canonical semantic form of e00 a.transcript',
              '' if out == want else 'golden %s differs or missing; diff:\n%s' % (
                  golden, ''.join(__import__('difflib').unified_diff(
                      (want or '').splitlines(True), out.splitlines(True), 'golden', 'now'))))
    # raw mode = transcript minus seq, @ns, cfg (N1, N2, N7) and cut (N17)
    b = os.path.join(full, 'b.transcript')
    rc, out = run(tnorm + ['--raw', '--no-info', b])
    body = [l for l in out.splitlines() if not l.startswith('#')]
    want = []
    for l in open(b):
        if l.startswith('#'):
            continue
        l = re.sub(r' @\d+$', '', l.rstrip('\n')).split(' ', 1)[1]
        if l.startswith('S hook hook cmd=echo src=simctl args=__END__'):
            break
        if ' cfg+0x' in l:
            continue
        want.append(l)
    tap.check(rc == 0 and body == want, 'tnorm --raw: drops seq (N1), @ns (N2), cfg (N7), cuts at __END__ (N17)',
              '\n'.join('raw: ' + x for x in body[:5]) + '\n' + '\n'.join('want: ' + x for x in want[:5]))
    rc, out = run(tnorm + ['--raw', '--keep-cfg', '--no-info', b])
    tap.check(rc == 0 and sum(' cfg+0x' in l for l in out.splitlines()) == 6,
              'tnorm --raw --keep-cfg keeps the 6 cfg lines')
    rc, out = run(tnorm + ['--stream', 'rpmsg.*', os.path.join(full, 'a.transcript')])
    streams = [l[3:] for l in out.splitlines() if l.startswith('== ') and not l.startswith('== X') and
               not l.startswith('== info')]
    tap.check(rc == 0 and streams and all(fnmatch.fnmatchcase(s, 'rpmsg.*') for s in streams),
              'tnorm --stream rpmsg.* selects only rpmsg streams', ' '.join(streams))
    rc, out = run(tnorm + ['--cls', 'X', '--no-info', os.path.join(full, 'a.transcript')])
    tap.check(rc == 0 and not any(l.startswith(('S ', 'A ', 'D ')) for l in out.splitlines()),
              'tnorm --cls X prints no S/A/D record')
    rc, out = run(tnorm + ['--global-order', '--no-info', os.path.join(full, 'a.transcript')])
    lines = [l for l in out.splitlines() if not l.startswith('#')]
    tap.check(rc == 0 and lines and lines[0].startswith('pci ') and lines[1].startswith('rsc '),
              'tnorm --global-order keeps transcript order with the stream as first column', '\n'.join(lines[:3]))
    rc, out = run(tnorm + ['--include-b', '--include-mask', '--no-info', os.path.join(full, 'a.transcript')])
    tap.check(rc == 0 and '== pci.mask' in out and 'lqtbl-reads' in out,
              'tnorm --include-b --include-mask keeps class B and the pci.mask stream')
    rc, out = run(tnorm + ['--strict', '--no-info', os.path.join(full, 'a.transcript')])
    tap.check(rc == 0 and 'mode=reg' in out, 'tnorm --strict keeps mode= (N8 --strict)')
    rc, out = run(tnorm + ['--no-cut', '--no-info', os.path.join(full, 'a.transcript')])
    tap.check(rc == 0 and 'cmd=echo' in out and 'not cut' in out, 'tnorm --no-cut ignores the __END__ marker')
    rc, out = run(tnorm + [os.path.join(HERE, 'cases', 'x04-empty', 'b.transcript')])
    tap.check(rc == 2, 'tnorm exits 2 on a transcript without parseable lines', out)
    # specific normalisation facts of the full case
    rc, out = run(tnorm + ['--no-info', os.path.join(full, 'b.transcript')])
    checks = [
        ('N3/N15 register-before-use: 4-byte dma writes resolved to ap:vring0/ap:rpmsgbuf',
         'vring0.dma=ap:vring0' in out and 'bufs_dma=ap:rpmsgbuf' in out),
        ('N14 AP ns reply address rewritten to an ape token', '{ape#1}' in out),
        ('N14 seqno byte masked', 'data=??' in out and 'data=c4' not in out),
        ('N5 seq=+k inserted', 'seq=+2' in out),
        ('N12 kick/notify/msi/ipc-ack/vq-used removed',
         not re.search(r'^(S|D) (kick|notify|msi|ipc-ack|vq-used)( |$)', out, re.M)),
        ('N7 retry key dropped', 'retry=' not in out),
        ('N8 mode key dropped', not re.search(r'^S ipc-(tx|rx) .*mode=', out, re.M)),
        ('N10 iATU snapshot present', 'S win r=8 base=bar4+0x421000' in out),
    ]
    for name, ok in checks:
        tap.check(rc == 0 and ok, 'tnorm fact: ' + name)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--verbose', action='store_true')
    ap.add_argument('--case', default='*')
    ap.add_argument('--tools', default=os.path.dirname(HERE))
    a = ap.parse_args()
    tap = Tap(a.verbose)
    print('# tools self-test: tnorm/tdiff from %s, python %s' % (a.tools, sys.version.split()[0]))
    cases = sorted(d for d in os.listdir(os.path.join(HERE, 'cases'))
                   if fnmatch.fnmatchcase(d, a.case))
    for name in cases:
        run_case(tap, a.tools, os.path.join(HERE, 'cases', name), name)
    if a.case == '*':
        unit_checks(tap, a.tools)
    print('1..%d' % tap.n)
    print('# %d checks, %d failed, %d cases' % (tap.n, tap.fail, len(cases)))
    return 1 if tap.fail else 0


if __name__ == '__main__':
    sys.exit(main())
