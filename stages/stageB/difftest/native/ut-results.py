#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
ut-results.py - host side of the P3 userspace payloads.

  ut-results.py extract LOG OUTDIR     sections "UT <NAME>" of a bring-up serial log -> files,
                                       sha256 check, strace normalisation, TAP result lines
  ut-results.py compare DIR_A DIR_B    compare two extracted runs (P3 pass criterion 8 (h)):
                                       driver stdout, normalised strace, ABI result lines, cli

Files written by extract: env.txt driver.out driver.err driver.rc strace.raw strace.norm
diff-vs-copro-sim.txt abi.tap abi.results abi.err abi.rc test_host.txt cli.txt summary.txt
(only those whose section exists). abi.results = TAP result lines without diagnostics.
"""
import hashlib
import os
import re
import subprocess
import sys

NAMES = {
    'ENV': 'env.txt', 'DRIVER-STDOUT': 'driver.out', 'DRIVER-STDERR': 'driver.err',
    'DRIVER-RC': 'driver.rc', 'STRACE-RAW': 'strace.raw', 'DIFF-VS-COPRO-SIM': 'diff-vs-copro-sim.txt',
    'ABI-TAP': 'abi.tap', 'ABI-STDERR': 'abi.err', 'ABI-RC': 'abi.rc', 'TEST-HOST': 'test_host.txt',
    'CLI': 'cli.txt',
}
BEGIN = re.compile(r'^-----BEGIN PSL UT (.+)-----$')
SHA = re.compile(r'^ut: sha256 (\S+) (\S+) (\d+)$')
HERE = os.path.dirname(os.path.abspath(__file__))


def extract(log, outdir):
    with open(log, encoding='latin-1') as f:
        lines = f.read().split('\n')
    os.makedirs(outdir, exist_ok=True)
    found, problems, i = {}, [], 0
    while i < len(lines):
        m = BEGIN.match(lines[i])
        if not m:
            i += 1
            continue
        name, body, j = m.group(1), [], i + 1
        end = '-----END PSL UT %s-----' % name
        while j < len(lines) and lines[j] != end:
            body.append(lines[j])
            j += 1
        if j >= len(lines):
            problems.append('section %s not terminated' % name)
        text = '\n'.join(body) + ('\n' if body else '')
        sm = SHA.match(lines[j + 1]) if j + 1 < len(lines) else None
        status = 'no-checksum'
        if sm and sm.group(1) == name:
            want = sm.group(2)
            if want == 'missing':
                status = 'file-missing-in-guest'
            else:
                cands = [text.encode('latin-1'), text[:-1].encode('latin-1')] if text else [b'']
                status = 'sha256-ok' if any(hashlib.sha256(c).hexdigest() == want for c in cands) else 'SHA256-MISMATCH'
                if status != 'sha256-ok':
                    problems.append('section %s: sha256 mismatch (serial corruption or interleaving?)' % name)
        fn = NAMES.get(name, name.lower().replace(' ', '_') + '.txt')
        with open(os.path.join(outdir, fn), 'w', encoding='latin-1') as f:
            f.write(text)
        found[name] = (fn, len(body), status)
        i = j + 1
    summary = ['log: %s' % log]
    done = [ln for ln in lines if ln.startswith('psl-init: done')]
    summary.append('init: %s' % (done[0] if done else "NO 'psl-init: done' line"))
    summary.append('kernel panic lines: %d' % sum('Kernel panic' in ln for ln in lines))
    verdict = [ln for ln in lines if ln.startswith('[bringup] verdict=')]
    summary.append('bringup: %s' % (verdict[-1] if verdict else 'no verdict line'))
    for name, (fn, n, st) in sorted(found.items()):
        summary.append('section %-18s -> %-24s %5d lines  %s' % (name, fn, n, st))
    if 'STRACE-RAW' in found:
        r = subprocess.run([sys.executable, '-I', os.path.join(HERE, 'strace-norm.py'),
                            os.path.join(outdir, 'strace.raw'), os.path.join(outdir, 'strace.norm')],
                           capture_output=True, text=True)
        summary.append('strace.norm: %s' % (r.stderr.strip() or 'rc=%d' % r.returncode))
        if r.returncode:
            problems.append('strace-norm failed: %s' % r.stdout.strip())
    if 'ABI-TAP' in found:
        with open(os.path.join(outdir, 'abi.tap'), encoding='latin-1') as f:
            tap = f.read().split('\n')
        res = [ln for ln in tap if re.match(r'^(not )?ok \d+ ', ln)]
        with open(os.path.join(outdir, 'abi.results'), 'w') as f:
            f.write('\n'.join(res) + ('\n' if res else ''))
        nok = sum(ln.startswith('not ok') for ln in res)
        skip = sum('# SKIP' in ln for ln in res)
        plan = [ln for ln in tap if re.match(r'^1\.\.\d+$', ln)]
        summary.append('abi: plan %s, %d results: %d ok, %d not ok, %d skip' % (
            plan[0] if plan else '?', len(res), len(res) - nok - skip, nok, skip))
    for p in problems:
        summary.append('PROBLEM: %s' % p)
    text = '\n'.join(summary) + '\n'
    with open(os.path.join(outdir, 'summary.txt'), 'w') as f:
        f.write(text)
    sys.stdout.write(text)
    return 1 if problems else 0


def compare(a, b):
    rc = 0
    for fn in ('driver.out', 'strace.norm', 'abi.results', 'cli.txt', 'test_host.txt'):
        pa, pb = os.path.join(a, fn), os.path.join(b, fn)
        if not os.path.exists(pa) and not os.path.exists(pb):
            continue
        if not (os.path.exists(pa) and os.path.exists(pb)):
            print('%-14s only in %s' % (fn, a if os.path.exists(pa) else b))
            rc = 1
            continue
        r = subprocess.run(['diff', '-u', pa, pb], capture_output=True, text=True)
        if r.returncode == 0:
            print('%-14s IDENTICAL' % fn)
        else:
            n = sum(1 for ln in r.stdout.split('\n') if ln[:1] in '+-' and ln[:3] not in ('+++', '---'))
            print('%-14s DIFFERENT (%d lines)' % (fn, n))
            sys.stdout.write(''.join('    ' + ln + '\n' for ln in r.stdout.split('\n')[:60]))
            rc = 1
    return rc


def main(argv):
    if len(argv) == 3 and argv[0] == 'extract':
        return extract(argv[1], argv[2])
    if len(argv) == 3 and argv[0] == 'compare':
        return compare(argv[1], argv[2])
    print(__doc__.strip())
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
