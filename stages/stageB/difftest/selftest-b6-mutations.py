#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
selftest-b6-mutations.py - injected-defect test of the stage B6 (HDMA) comparison. Same method
as selftest-b8-mutations.py: each case copies a (b) run directory of the B6 matrix
(out/b6/final/b/<name>), injects ONE synthetic change and compares it with the matching (a) run.
It answers the question the differential rests on: does the comparison catch a dropped or
altered transfer, or does rule N20 hide it? Expected FAIL for every behavioural change, PASS
only for what the rules leave out on purpose (EXPECT_PASS, each with its rule).

  difftest/selftest-b6-mutations.py [--a out/b6/final/a] [--b out/b6/final/b] [--keep]
                                   [--log FILE]

The verdict of a case is the verdict of difftest/compare.sh --pair a-b (boot checks, the
user-visible result lines of the test client and tdiff --semantic with N20), except for the
run name "errors", whose documented differences (difftest/b6-expect) are subtracted first by
comparing the mutated copy with the (b) original instead.
Log: logs/b6-final-mutations.log; work dirs out/b6/final/mut/<case>/ (deleted unless --keep).
Exit 0 when every case gave its expected verdict.
"""
import os
import re
import shutil
import subprocess
import sys

S = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = S + '/logs/b6-final-mutations.log'
FILES = ['serial.log', 'stdout.txt', 'info.txt', 'summary.txt', 'modules.list', 'run.args',
         'inputs.txt', 'qemu.txt', 'kernel.txt']


def tr(d, name):
    p = '%s/%s.transcript' % (d, name)
    return p, open(p, encoding='latin-1').read().split('\n')


def put(p, lines):
    open(p, 'w', encoding='latin-1').write('\n'.join(lines))


def find(lines, pat, nth=0):
    hits = [i for i, l in enumerate(lines) if re.search(pat, l)]
    if len(hits) <= nth:
        raise SystemExit('pattern not found: %s' % pat)
    return hits[nth]


# ---------------------------------------------------------------- transfers (device level)
def m_drop_transfer(d, n):
    """the whole doorbell of one transfer: start, elements, done, completion MSI"""
    p, L = tr(d, n)
    i = find(L, r' S hdma start ch=0 dir=rd ', 6)
    j = find(L[i:], r' D hdma msi ch=0 dir=rd ') + i
    del L[i:j + 1]
    put(p, L)
    return 'one complete transfer (doorbell .. completion MSI) missing'


def m_drop_doorbell(d, n):
    """only the AP's doorbell write: the engine records stay"""
    p, L = tr(d, n)
    i = find(L, r' A hdma W hdma\+0x104 4 0x00000001', 6)
    del L[i]
    put(p, L)
    return "the AP's doorbell write of one transfer missing (read channel 0)"


def m_done_crc(d, n):
    p, L = tr(d, n)
    i = find(L, r' D hdma done ch=0 dir=rd st=done ', 4)
    L[i] = re.sub(r'crc=0x[0-9a-f]+', 'crc=0xdeadbeef', L[i])
    put(p, L)
    return 'the crc of one transfer changed (the engine moved other bytes)'


def m_elem_size(d, n):
    p, L = tr(d, n)
    i = find(L, r' D hdma xfer ch=0 dir=rd .* sz=0x1000 ', 8)
    L[i] = L[i].replace('sz=0x1000', 'sz=0xffc')
    put(p, L)
    return 'the length of one link-list element changed (0x1000 -> 0xffc)'


def m_drop_element(d, n):
    p, L = tr(d, n)
    i = find(L, r' D hdma xfer ch=0 dir=rd i=5 ')
    del L[i]
    put(p, L)
    return 'one link-list element of a scatter-gather transfer missing'


def m_llp_region(d, n):
    """the link list of a transfer in another list region (write channel 1 instead of 0)"""
    p, L = tr(d, n)
    i = find(L, r' A hdma W hdma\+0x10 4 0x06400000')
    L[i] = L[i].replace('0x06400000', '0x06408000')
    put(p, L)
    return 'the link-list pointer of one transfer names another list region'


def m_msi_vector(d, n):
    p, L = tr(d, n)
    i = find(L, r' D hdma msi ch=1 dir=rd kind=stop ')
    L[i] = L[i].replace('data=+6 v=6', 'data=+7 v=7')
    put(p, L)
    return 'the completion of one channel reported on another MSI vector'


def m_msgdata_value(d, n):
    """the value the engine would use for the completion MSI of read channel 2"""
    p, L = tr(d, n)
    i = find(L, r' A hdma W hdma\+0x5a8 4 0x00000007')
    L[i] = L[i].replace('0x00000007', '0x00000004')
    put(p, L)
    return 'msi_msgdata of read channel 2 configured with another vector number'


def m_msgdata_extra_write(d, n):
    """an extra write that is corrected before the next doorbell (N20 c)"""
    p, L = tr(d, n)
    i = find(L, r' A hdma W hdma\+0x5a8 4 0x00000007')
    L[i:i] = [L[i].replace('0x00000007', '0x00000003')]
    put(p, L)
    return 'an extra msi_msgdata write that the next write corrects'


def m_int_setup(d, n):
    p, L = tr(d, n)
    i = find(L, r' A hdma W hdma\+0x188 4 0x00000078', 3)
    L[i] = L[i].replace('0x00000078', '0x00000058')
    put(p, L)
    return 'int_setup of one transfer programmed with another interrupt mask'


def m_cycle_sync(d, n):
    p, L = tr(d, n)
    i = find(L, r' A hdma W hdma\+0x118 4 0x00000003', 3)
    L[i] = L[i].replace('0x00000003', '0x00000001')
    put(p, L)
    return 'cycle_sync of one transfer programmed with another value'


def m_ap_address(d, n):
    """the AP-side address of one element (masked by N20 d)"""
    p, L = tr(d, n)
    i = find(L, r' D hdma xfer ch=0 dir=rd i=0 sar=ap:\?')
    L[i] = re.sub(r'sar=ap:\?\w+', 'sar=ap:?999', L[i])
    put(p, L)
    return 'the AP-side address of one element renumbered'


def m_swap_concurrent(d, n):
    """two transfers of a concurrent scenario swapped between channels (N20 e)"""
    p, L = tr(d, n)
    i = find(L, r' S hdma start ch=0 dir=rd .* sc=|b6:~h7-4jobs')
    i = find(L, r'args=b6:~h7-4jobs')
    blocks = []
    for k in range(i, len(L)):
        if ' S hdma start ch=' in L[k] and ' dir=rd ' in L[k]:
            blocks.append(k)
        if len(blocks) == 2 and 'args=b6:' in L[k]:
            break
    if len(blocks) < 2:
        raise SystemExit('two concurrent transfers not found')
    a, b = blocks[0], blocks[1]
    for k in (a, b):
        pass
    # swap the channel number of the two doorbell blocks (start .. msi)
    def block(k):
        j = k
        while ' D hdma msi ' not in L[j]:
            j += 1
        return list(range(k, j + 1))
    ba, bb = block(a), block(b)
    cha = re.search(r'ch=(\d+)', L[a]).group(1)
    chb = re.search(r'ch=(\d+)', L[b]).group(1)
    if cha == chb:
        raise SystemExit('the two concurrent transfers used the same channel')
    for k in ba:
        L[k] = re.sub(r'ch=%s ' % cha, 'ch=%s ' % chb, L[k])
    for k in bb:
        L[k] = re.sub(r'ch=%s ' % chb, 'ch=%s ' % cha, L[k])
    put(p, L)
    return 'two transfers of a concurrent scenario swapped between channels'


def m_abort_record(d, n):
    p, L = tr(d, n)
    i = find(L, r' X hdma abort .* why=inject')
    del L[i]
    put(p, L)
    return 'the abort diagnostic of the injected abort missing'


# ---------------------------------------------------------------- user-visible output
def m_user_drop_result(d, n):
    p = d + '/stdout.txt'
    L = open(p).read().split('\n')
    del L[find(L, r'^hdma-test: RESULT tag=big-1m .* dir=d2h ')]
    open(p, 'w').write('\n'.join(L))
    return 'one RESULT line of the test client missing'


def m_user_crc(d, n):
    p = d + '/stdout.txt'
    L = open(p).read().split('\n')
    i = find(L, r'^hdma-test: RESULT tag=h4-vmalloc-64k .* dir=d2h ')
    L[i] = re.sub(r'crc=0x[0-9a-f]+', 'crc=0x12345678', L[i])
    open(p, 'w').write('\n'.join(L))
    return 'the crc of one result line changed'


def m_user_verify(d, n):
    p = d + '/stdout.txt'
    L = open(p).read().split('\n')
    i = find(L, r'^hdma-test: RESULT tag=rep-16 .* dir=d2h .* verify=ok$')
    L[i] = L[i].replace('verify=ok', 'verify=fail@7')
    open(p, 'w').write('\n'.join(L))
    return 'one verified read-back reported as a mismatch'


def m_user_vram(d, n):
    p = d + '/stdout.txt'
    L = open(p).read().split('\n')
    i = find(L, r'^b6-hdma: CHECK|^b6-h12: CHECK .* vram ')
    i = find(L, r'CHECK .* vram ')
    L[i] = L[i].replace('match', 'MISMATCH')
    open(p, 'w').write('\n'.join(L))
    return "the model's checksum of the Vivian side reported as a mismatch"


CASES = [
    ('M01-drop-transfer', 'xfer', m_drop_transfer),
    ('M02-drop-doorbell', 'xfer', m_drop_doorbell),
    ('M03-done-crc', 'xfer', m_done_crc),
    ('M04-element-size', 'xfer', m_elem_size),
    ('M05-drop-element', 'xfer', m_drop_element),
    ('M06-llp-region', 'xfer', m_llp_region),
    ('M07-msi-vector', 'xfer', m_msi_vector),
    ('M08-msgdata-value', 'xfer', m_msgdata_value),
    ('M09-int-setup', 'xfer', m_int_setup),
    ('M10-cycle-sync', 'xfer', m_cycle_sync),
    ('M11-abort-record', 'errors', m_abort_record),
    ('M12-user-drop-result', 'xfer', m_user_drop_result),
    ('M13-user-crc', 'xfer', m_user_crc),
    ('M14-user-verify', 'xfer', m_user_verify),
    ('M15-user-vram', 'xfer', m_user_vram),
    ('M16-msgdata-extra-write', 'xfer', m_msgdata_extra_write),
    ('M17-ap-address', 'xfer', m_ap_address),
    ('M18-swap-concurrent', 'conc', m_swap_concurrent),
]
EXPECT_PASS = {
    'M16-msgdata-extra-write':
        'N20 c: the MSI configuration is compared by the value the engine would use, not by the '
        'sequence of writes (the mainline route needs a fix-up write after dw_edma_probe)',
    'M17-ap-address':
        'N20 d: the AP-side address of an element is the DMA address of the client buffer, a '
        'property of the allocator; what was moved is compared by the per-element crc',
    'M18-swap-concurrent':
        'N20 e: inside a scenario marked as concurrent (b6:~<tag>) the records are a multiset '
        'with the channel masked: which job gets which free channel is up to the allocator',
}


def main():
    keep = '--keep' in sys.argv
    log = LOG
    if '--log' in sys.argv:
        log = os.path.abspath(sys.argv[sys.argv.index('--log') + 1])
    A = S + '/out/b6/final/a'
    B = S + '/out/b6/final/b'
    if '--a' in sys.argv:
        A = os.path.abspath(sys.argv[sys.argv.index('--a') + 1])
    if '--b' in sys.argv:
        B = os.path.abspath(sys.argv[sys.argv.index('--b') + 1])
    out = ['# selftest-b6-mutations.py: a mutated copy of %s/<name> compared with %s/<name> '
           '(run name "errors": with the unmutated %s/<name>, so that the documented stock '
           'differences are not counted); verdict = difftest/compare.sh (semantic, N20)'
           % (os.path.relpath(B, S), os.path.relpath(A, S), os.path.relpath(B, S)), '']
    bad = 0
    for cid, name, fn in CASES:
        d = '%s/out/b6/final/mut/%s' % (S, cid)
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
        src = '%s/%s' % (B, name)
        for f in FILES + [name + '.transcript']:
            if os.path.exists(src + '/' + f):
                shutil.copy(src + '/' + f, d + '/' + f)
        desc = fn(d, name)
        ref = ('%s/%s' % (A, name)) if name != 'errors' else src
        r = subprocess.run(['bash', S + '/difftest/compare.sh', '--pair', 'a-b', '--name', name,
                            ref, d], capture_output=True, text=True)
        m = re.search(r'^verdict: (\S+)', r.stdout, re.M)
        verdict = m.group(1) if m else 'ERROR rc=%d' % r.returncode
        want = 'PASS' if cid in EXPECT_PASS else 'FAIL'
        ok = verdict == want
        bad += not ok
        diffs = [l.strip() for l in r.stdout.split('\n')
                 if re.match(r'^(stdout|transcript|exit code|payload_rc|boot|latency)\s', l)
                 and ('DIFFERENT' in l or 'FAIL' in l or 'OUT OF BOUND' in l)]
        diffs += [l.strip() for l in r.stdout.split('\n') if re.match(r'^    --- (count|stream|regs) ', l)]
        out.append('%-25s %-7s compare.sh=%-5s expected=%-4s %s | %s%s' % (
            cid, name, verdict, want, 'ok' if ok else 'UNEXPECTED', desc,
            ('  [by design: %s]' % EXPECT_PASS[cid]) if cid in EXPECT_PASS else ''))
        for x in diffs[:4]:
            out.append('%27s %s' % ('', x))
        if not keep:
            shutil.rmtree(d, ignore_errors=True)
    if not keep:
        try:
            os.rmdir(S + '/out/b6/final/mut')
        except OSError:
            pass
    out.append('')
    out.append('RESULT: %d/%d cases as expected (%d must be caught, %d pass by design)'
               % (len(CASES) - bad, len(CASES), len(CASES) - len(EXPECT_PASS), len(EXPECT_PASS)))
    open(log, 'w').write('\n'.join(out) + '\n')
    print('\n'.join(out))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
