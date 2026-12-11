#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
selftest-mutations.py - regression test of the P3 comparison rules against injected defects
(P3 fix phase, docs/p3-fixes.md V3-V9; N12 batching rule O-2, docs/p3-fixes.md section 7).
M01-M24 are the mutations of the verify-diff counter-example test (out/verify-diff/bin/
vd-mutate.py, key verify-diff); M25-M27 (O-2) check the boundary of the N12 batching tolerance.
Each one copies a final (b) run directory, injects ONE synthetic change and runs
difftest/compare.sh --pair a-b (default options: semantic, batching tolerance on) against the
matching (a) run. Expected: FAIL for every real behavioural change; PASS only for the changes
that are outside the compared record by design (EXPECT_PASS, each with its rule) - since O-2 this
includes one missing batched kick / notification (M06, M08: a known blind spot, indistinguishable
from valid coalescing).

  difftest/selftest-mutations.py [--a out/p3/a] [--b out/p3/b] [--keep] [--log FILE]

Log: logs/p3-fix-mutations.log (or --log); work dirs out/p3/fix/mut/<case>/ (deleted unless --keep).
Exit 0 when every case gave its expected verdict.
"""
import os
import re
import shutil
import subprocess
import sys

S = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = S + '/logs/p3-fix-mutations.log'
FILES = ['serial.log', 'driver.out', 'driver.rc', 'strace.norm', 'env.txt', 'abi.results',
         'cli.txt', 'summary.txt', 'modules.list', 'run.args']


def tr_lines(d, name):
    p = '%s/%s.transcript' % (d, name)
    return p, open(p, encoding='latin-1').read().split('\n')


def find(lines, pat, nth=0):
    hits = [i for i, l in enumerate(lines) if re.search(pat, l)]
    if len(hits) <= nth:
        raise SystemExit('pattern not found: %s' % pat)
    return hits[nth]


# --- mutations: f(dir, name) edits files in place; return a short description of what changed
def m_dup_apinst(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'lipc\.0x22231308 ipc-tx')
    blk = L[i:i + 4]          # tx, lq ap-instance, hs ready, rx (b order)
    blk = [x for x in blk if 'lipc.0x22231308' in x or 'op=ap-instance' in x]
    L[i + 4:i + 4] = blk
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return 'AP-instance command 0x22231308 sent twice back-to-back (2nd tx + lq ap-instance + rx inserted)'


def m_dup_rpmsg(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'rpmsg\.v0x0 rpmsg dir=a2v')
    L.insert(i + 1, L[i])
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return 'name-service lookup rpmsg (a2v to 0x0) delivered twice, identical frame, no reply in between'


def m_dup_lookup_reply(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'rpmsg\.v0x0 rpmsg dir=a2v')
    L[i + 3:i + 3] = L[i:i + 3]
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return 'name-service lookup + ns + reply repeated (period-3 block)'


def m_dup_trk(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'trk cmd=0xa ')
    L.insert(i + 1, L[i])
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return 'tracking START command decoded twice consecutively (duplicate a2v without reply in between)'


def m_drop_ack(d, n):
    p, L = tr_lines(d, n)
    del L[find(L, r' ipc-ack d=4 c=2')]
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return 'AP never acks one register-mode (4,2) message (ipc-ack record removed)'


def m_drop_kick(d, n):
    p, L = tr_lines(d, n)
    del L[find(L, r' vq0 kick q=0', 3)]
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return 'one vq0 kick missing'


def m_extra_kicks(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r' vq0 kick q=0', 3)
    L[i + 1:i + 1] = [L[i]] * 5
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return '5 spurious extra vq0 kicks'


def m_drop_msi(d, n):
    p, L = tr_lines(d, n)
    del L[find(L, r'D pci msi v=11', 2)]
    del L[find(L, r'D vq0 notify', 2)]
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return 'one MSI 11 + vq0 notify missing'


def m_drop_3_kicks(d, n):
    p, L = tr_lines(d, n)
    for k in (5, 4, 3):
        del L[find(L, r' vq0 kick q=0', k)]
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return 'three vq0 kicks missing (beyond the batching tolerance max(1, 5 %))'


def m_drop_vq_used(d, n):
    p, L = tr_lines(d, n)
    del L[find(L, r'D vq0 vq-used q=0', 3)]
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return 'one vq0 vq-used missing (a received buffer never returned: per buffer, exact)'


def m_drop_vq1_kick(d, n):
    p, L = tr_lines(d, n)
    del L[find(L, r' vq1 kick q=1', 3)]
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return 'one vq1 kick missing (a sent message never signalled: per message, exact)'


def m_v11_masked(d, n):
    p, L = tr_lines(d, n)
    L = [x for x in L if not re.search(r'msi-mask v=11 m=0', x)]
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return 'vector 11 never unmasked (all msi-mask v=11 m=0 records removed)'


def m_mode_reg(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'lipc\.0x22231308 ipc-tx', 1)
    L[i] = L[i].replace('mode=mem', 'mode=reg')
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return '2nd AP-instance command sent in register mode while the channel is in memory mode'


def m_store_ob(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'S hs hs state=done')
    L[i:i] = ['0 A iatu W iatu+0x8 4 0xdead0000 sym=ob0.LOWER_BASE',
              '0 A iatu W iatu+0x0 4 0x80000000 sym=ob0.CTRL1']
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return 'driver programs an OUTBOUND iATU region (store-only on the model) with a bogus address'


def m_store_mbx(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'S hs hs state=done')
    L[i:i] = ['0 A ipc.d4c4 W mbx+0x104 4 0x00000001 sym=c4.DSET']
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return 'driver writes a store-only mailbox register (c4.DSET) that stock writes too'


def m_drop_ready(d, n):
    p, L = tr_lines(d, n)
    del L[find(L, r'S hs hs state=ready')]
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return 'handshake never reaches ready (sanity)'


def m_add_x(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'S hs hs state=done')
    L.insert(i, '0 X pci dma-outside-iova addr=0x1000 size=0x1000')
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return 'class-X diagnostic added (sanity)'


def m_drop_2nd_apinst(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'lipc\.0x22231308 ipc-tx', 1)
    blk = [k for k in range(i, i + 3) if 'lipc.0x22231308' in L[k] or 'op=ap-instance' in L[k]]
    for k in reversed(blk):
        del L[k]
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return 'AP instance NOT re-created after LQ offline/online (2nd tx / lq ap-instance / rx removed)'


def m_drop_2nd_apinst_lipc_only(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'lipc\.0x22231308 ipc-tx', 1)
    blk = [k for k in range(i, i + 3) if 'lipc.0x22231308' in L[k]]
    for k in reversed(blk):
        del L[k]
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return '2nd AP-instance tx/rx removed from the lipc stream only (lq record kept)'


def m_apinst_late(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'lipc\.0x22231308 ipc-tx')
    blk = [L[k] for k in range(i, i + 4) if 'lipc.0x22231308' in L[k] or 'op=ap-instance' in L[k]]
    for k in reversed([k for k in range(i, i + 4) if 'lipc.0x22231308' in L[k] or 'op=ap-instance' in L[k]]):
        del L[k]
    j = find(L, r'hook cmd=call src=simctl')
    L[j:j] = blk
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return '1st AP instance created only after rpmsg channels are up (moved before the drv_echo call hook)'


def m_seqno(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'rpmsg\.v0x410 rpmsg dir=a2v')
    L[i] = re.sub(r'data=..', 'data=ff', L[i])
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return 'LiteRPC seqno byte changed (by design N14)'


def m_payload_byte(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'rpmsg\.v0x410 rpmsg dir=a2v')
    L[i] = L[i].replace('68656c6c6f', '68656c6c70')
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    return 'one rpmsg payload byte changed (sanity)'


def m_wait_slow(d, n):
    p = d + '/serial.log'
    s = open(p, encoding='latin-1').read()
    s2 = re.sub(r'(psl-waitfor: \S+ present after )[0-9.]+ s', r'\g<1>29.95 s', s)
    s2 = re.sub(r'(# info: prerequisites after )\d+( ms:)', r'\g<1>29950\2', s2)
    assert s2 != s
    open(p, 'w', encoding='latin-1').write(s2)
    return 'devices became ready only after 29.95 s (timeout 30 s) instead of < 1 s'


def m_modfail(d, n):
    p = d + '/serial.log'
    s = open(p, encoding='latin-1').read()
    s2 = re.sub(r'psl-init: done: modules ok=(\d+) failed=0', lambda m: 'psl-init: done: modules ok=%d failed=1' % (int(m.group(1)) - 1), s, count=1)
    assert s2 != s
    open(p, 'w', encoding='latin-1').write(s2)
    return 'one module failed to load (psl-init: done ... failed=1), all results unchanged'


def m_env_nolq(d, n):
    for f in ('serial.log', 'env.txt'):
        p = d + '/' + f
        if not os.path.exists(p):
            continue
        s = open(p, encoding='latin-1').read()
        s = s.replace('module=psl_litequeue\n', '')
        open(p, 'w', encoding='latin-1').write(s)
    return 'ENV module list lacks psl_litequeue (by design U1: info only)'


def m_pose_shift(d, n):
    p = d + '/cli.txt'
    L = open(p, encoding='latin-1').read().split('\n')
    i = [k for k, l in enumerate(L) if 'ts=' in l][9]
    L[i] = re.sub(r'ts=(\d+)', lambda m: 'ts=%d' % (int(m.group(1)) + 1000000), L[i])
    open(p, 'w', encoding='latin-1').write('\n'.join(L))
    sp = d + '/serial.log'
    s = open(sp, encoding='latin-1').read().split('\n')
    k = [j for j, l in enumerate(s) if 'ts=' in l][9]
    s[k] = re.sub(r'ts=(\d+)', lambda m: 'ts=%d' % (int(m.group(1)) + 1000000), s[k])
    open(sp, 'w', encoding='latin-1').write('\n'.join(s))
    return '10th pose 1 ms late (sanity, U5)'


CASES = [
    ('M01-dup-apinst', 'scenario-static', m_dup_apinst),
    ('M02-dup-rpmsg-frame', 'scenario-static', m_dup_rpmsg),
    ('M03-dup-lookup+reply', 'scenario-static', m_dup_lookup_reply),
    ('M04-dup-trk', 'scenario-static', m_dup_trk),
    ('M05-drop-ipc-ack', 'scenario-static', m_drop_ack),
    ('M06-drop-kick', 'scenario-static', m_drop_kick),
    ('M07-extra-kicks', 'scenario-static', m_extra_kicks),
    ('M08-drop-msi+notify', 'scenario-static', m_drop_msi),
    ('M09-v11-never-unmasked', 'scenario-static', m_v11_masked),
    ('M10-mode-reg-in-mem', 'scenario-static', m_mode_reg),
    ('M11-outbound-iatu-write', 'scenario-static', m_store_ob),
    ('M12-store-mbx-write', 'scenario-static', m_store_mbx),
    ('M13-apinst-not-recreated', 'scenario-static', m_drop_2nd_apinst),
    ('M14-apinst-lipc-only-dropped', 'scenario-static', m_drop_2nd_apinst_lipc_only),
    ('M15-apinst-late', 'scenario-static', m_apinst_late),
    ('M16-seqno', 'scenario-static', m_seqno),
    ('M17-payload-byte', 'scenario-static', m_payload_byte),
    ('M18-drop-hs-ready', 'scenario-static', m_drop_ready),
    ('M19-add-X', 'scenario-static', m_add_x),
    ('M20-ready-after-29.95s', 'abi-common', m_wait_slow),
    ('M21-ready-after-29.95s-cli', 'cli', m_wait_slow),
    ('M22-module-load-failed', 'abi-common', m_modfail),
    ('M23-env-no-lq-module', 'abi-common', m_env_nolq),
    ('M24-pose-1ms-late', 'cli', m_pose_shift),
    ('M25-drop-3-kicks', 'scenario-static', m_drop_3_kicks),
    ('M26-drop-vq-used', 'scenario-static', m_drop_vq_used),
    ('M27-drop-vq1-kick', 'scenario-static', m_drop_vq1_kick),
]
# outside the compared record by design (rule): PASS expected
EXPECT_PASS = {
    'M06-drop-kick': 'N12 batching tolerance (O-2): one vq0 kick less is indistinguishable from valid kick '
                     'coalescing (limitation; 3 missing: M25 FAIL)',
    'M08-drop-msi+notify': 'N12 batching tolerance (O-2): one MSI 11 + vq0 notify less is indistinguishable '
                           'from valid notification coalescing (limitation)',
    'M09-v11-never-unmasked': 'N7: the pci.mask stream is not compared (stock masks vector 11 one extra time)',
    'M10-mode-reg-in-mem': 'N8: mode= is a transport detail (D6: stock sends in register mode)',
    'M23-env-no-lq-module': 'U1: the ENV section is configuration identity, info only',
}


def main():
    keep = '--keep' in sys.argv
    log = LOG
    if '--log' in sys.argv:
        log = os.path.abspath(sys.argv[sys.argv.index('--log') + 1])
    A = S + '/out/p3/a'
    B = S + '/out/p3/b'
    if '--a' in sys.argv:
        A = os.path.abspath(sys.argv[sys.argv.index('--a') + 1])
    if '--b' in sys.argv:
        B = os.path.abspath(sys.argv[sys.argv.index('--b') + 1])
    out = ['# selftest-mutations.py: base %s/<name> (mutated copy) vs %s/<name>; verdict = '
           'difftest/compare.sh --pair a-b (semantic)' % (os.path.relpath(B, S), os.path.relpath(A, S)), '']
    bad = 0
    for cid, name, fn in CASES:
        d = '%s/out/p3/fix/mut/%s' % (S, cid)
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
        src = '%s/%s' % (B, name)
        for f in FILES + [name + '.transcript']:
            if os.path.exists(src + '/' + f):
                shutil.copy(src + '/' + f, d + '/' + f)
        desc = fn(d, name)
        a = '%s/%s' % (A, name)
        r = subprocess.run(['bash', S + '/difftest/compare.sh', '--pair', 'a-b', '--name', name, a, d],
                           capture_output=True, text=True)
        m = re.search(r'^verdict: (\S+)', r.stdout, re.M)
        verdict = m.group(1) if m else 'ERROR rc=%d' % r.returncode
        want = 'PASS' if cid in EXPECT_PASS else 'FAIL'
        ok = verdict == want
        bad += not ok
        diffs = [l.strip() for l in r.stdout.split('\n')
                 if re.match(r'^(stdout|transcript|exit code|payload_rc|strace|abi results|cli|boot|latency)\s', l)
                 and ('DIFFERENT' in l or 'FAIL' in l or 'OUT OF BOUND' in l)]
        diffs += [l.strip() for l in r.stdout.split('\n') if re.match(r'^batching \(info\)', l)]
        diffs += [l.strip() for l in r.stdout.split('\n') if re.match(r'^    --- count ', l)]
        out.append('%-28s %-16s compare.sh=%-5s expected=%-4s %s | %s%s' % (
            cid, name, verdict, want, 'ok' if ok else 'UNEXPECTED', desc,
            ('  [by design: %s]' % EXPECT_PASS[cid]) if cid in EXPECT_PASS else ''))
        for x in diffs:
            out.append('%30s %s' % ('', x))
        if not keep:
            shutil.rmtree(d, ignore_errors=True)
    out.append('')
    out.append('RESULT: %d/%d cases as expected' % (len(CASES) - bad, len(CASES)))
    open(log, 'w').write('\n'.join(out) + '\n')
    print('\n'.join(out))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
