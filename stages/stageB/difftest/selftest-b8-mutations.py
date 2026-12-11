#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
selftest-b8-mutations.py - injected-defect test of the stage B8 comparison (sensor path + time
sync; docs/b8-integration.md section 4). Same method as selftest-mutations.py: each case copies
a (b) run directory of the B8 matrix (out/b8/final/b/<name>), injects ONE synthetic change and
runs difftest/compare.sh --pair a-b against the matching (a) run. Expected: FAIL for every
behavioural change (a dropped or altered sensor / time-sync message, a changed user-visible
line); PASS only for the changes the rules leave out by design (EXPECT_PASS, each with its rule).

  difftest/selftest-b8-mutations.py [--a out/b8/final/a] [--b out/b8/final/b] [--keep] [--log FILE]

Log: logs/b8-final-mutations.log (or --log); work dirs out/b8/final/mut/<case>/ (deleted unless
--keep). Exit 0 when every case gave its expected verdict.
"""
import os
import re
import shutil
import subprocess
import sys

S = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = S + '/logs/b8-final-mutations.log'
FILES = ['serial.log', 'env.txt', 'cli.txt', 'cli-stderr.txt', 'sensor-tap.txt', 'tsync-tap.txt',
         'summary.txt', 'modules.list', 'run.args']


def tr_lines(d, name):
    p = '%s/%s.transcript' % (d, name)
    return p, open(p, encoding='latin-1').read().split('\n')


def put(p, lines):
    open(p, 'w', encoding='latin-1').write('\n'.join(lines))


def find(lines, pat, nth=0):
    hits = [i for i, l in enumerate(lines) if re.search(pat, l)]
    if len(hits) <= nth:
        raise SystemExit('pattern not found: %s' % pat)
    return hits[nth]


def edit_line(path, pat, fn, nth=0):
    L = open(path, encoding='latin-1').read().split('\n')
    i = find(L, pat, nth)
    L[i] = fn(L[i])
    put(path, L)


# --- sensor path
def m_drop_config(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'rpmsg\.v0x412 sns op=config .*type=0x1 ', 1)
    # request frame, decoded record, reply frame
    j = max(k for k in range(i) if 'rpmsg.v0x412 rpmsg dir=a2v' in L[k])
    r = min(k for k in range(i, len(L)) if 'rpmsg.v0x412 rpmsg dir=v2a' in L[k])
    for k in sorted({j, i, r}, reverse=True):
        del L[k]
    put(p, L)
    return 'one sensor CONFIG exchange missing (request frame, sns record, reply frame)'


def m_config_rate(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'rpmsg\.v0x412 sns op=config .*rate=0xfa000 ', 2)
    j = max(k for k in range(i) if 'rpmsg.v0x412 rpmsg dir=a2v' in L[k])
    L[j] = L[j].replace('00a00f00', '00d00700', 1)       # 1000 Hz -> 500 Hz in the frame
    L[i] = L[i].replace('rate=0xfa000', 'rate=0x7d000')
    put(p, L)
    return 'one sensor CONFIG sent with another rate (500 Hz instead of 1000 Hz)'


def m_config_frame_only(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'rpmsg\.v0x412 sns op=config .*type=0xb ')
    j = max(k for k in range(i) if 'rpmsg.v0x412 rpmsg dir=a2v' in L[k])
    m = re.search(r'data=([0-9a-f]+)', L[j])
    data = m.group(1)
    L[j] = L[j].replace(data, data[:-2] + ('01' if data[-2:] == '00' else '00'))
    put(p, L)
    return 'last byte of a CONFIG request frame changed (a reserved byte the service does not decode)'


def m_drop_close(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'rpmsg\.v0x412 sns op=close ', 1)
    j = max(k for k in range(i) if 'rpmsg.v0x412 rpmsg dir=a2v' in L[k])
    r = min(k for k in range(i, len(L)) if 'rpmsg.v0x412 rpmsg dir=v2a' in L[k])
    for k in sorted({j, i, r}, reverse=True):
        del L[k]
    put(p, L)
    return 'one CLOSE_CHANNEL never sent (the service-side client leaks)'


def m_extra_open(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'rpmsg\.v0x412 sns op=open ', 1)
    j = max(k for k in range(i) if 'rpmsg.v0x412 rpmsg dir=a2v' in L[k])
    r = min(k for k in range(i, len(L)) if 'rpmsg.v0x412 rpmsg dir=v2a' in L[k])
    blk = [L[j], L[i], L[r]]
    L[r + 1:r + 1] = blk
    put(p, L)
    return 'a second OPEN_CHANNEL right after the first (the duplicate session of finding F-1)'


def m_drop_emit(d, n):
    p, L = tr_lines(d, n)
    del L[find(L, r'S lq sns-emit ', 7)]
    put(p, L)
    return 'one step-mode sensor event not produced (S lq sns-emit removed)'


def m_tap_line(d, n):
    edit_line(d + '/sensor-tap.txt', r'^ok \d+ - s06 ', lambda l: 'not ' + l)
    edit_line(d + '/serial.log', r'^ok \d+ - s06 ', lambda l: 'not ' + l)
    return 'sensor-abi case s06 reports not ok (TAP line)'


def m_cli_event(d, n):
    def f(l):
        return re.sub(r'idx=(\d+)', lambda m: 'idx=%d' % (int(m.group(1)) + 1), l, count=1)
    edit_line(d + '/cli.txt', r'^type= 1 .*idx=', f, 3)
    edit_line(d + '/serial.log', r'^type= 1 .*idx=', f, 3)
    return 'copro-cli imu prints another sample index for one event'


def m_timer_bg(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'B lq sns-emit .*src=timer', 2)
    del L[i]
    put(p, L)
    return 'one background (timer mode) sns-emit log line missing'


# --- time sync
def m_drop_ts_msg(d, n):
    p, L = tr_lines(d, n)
    del L[find(L, r'lipc\.0x30530705 ipc-rx', 4)]
    put(p, L)
    return 'one (4,5) time-sync message not delivered'


def m_ts_no_ack(d, n):
    p, L = tr_lines(d, n)
    del L[find(L, r' ipc-ack d=4 c=5', 4)]
    put(p, L)
    return 'one (4,5) time-sync message never acknowledged by the AP (ipc-ack removed)'


def m_arm_vts(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'S tsync pulse .*src=arm', 2)
    L[i] = re.sub(r'vts=0x([0-9a-f]+)', lambda m: 'vts=0x%x' % (int(m.group(1), 16) + 1), L[i])
    put(p, L)
    return 'vts of an absolute-schedule pulse off by 1 ns'


def m_hook_mcu(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'S tsync pulse .*src=hook', 1)
    L[i] = L[i].replace('mcu_off=0x186a0', 'mcu_off=0x186a1')
    put(p, L)
    return 'coproMcuOffset of a relative pulse differs'


def m_hook_tick(d, n):
    p, L = tr_lines(d, n)
    i = find(L, r'S tsync pulse .*src=hook', 1)
    L[i] = re.sub(r'tick=0x([0-9a-f]+)', lambda m: 'tick=0x%x' % (int(m.group(1), 16) + 12345), L[i])
    put(p, L)
    return 'a relative pulse latched 0.6 ms later (tick only)'


def m_push_value(d, n):
    def f(l):
        return re.sub(r'copro_offset=(-?\d+)', lambda m: 'copro_offset=%d' % (int(m.group(1)) + 1), l)
    edit_line(d + '/cli.txt', r'^push 2 copro_offset=', f)
    edit_line(d + '/serial.log', r'^push 2 copro_offset=', f)
    return 'copro-cli timesync prints an offset 1 ns off for one push'


def m_push_none(d, n):
    edit_line(d + '/cli.txt', r'^push 3 ok$', lambda l: 'push 3 none')
    edit_line(d + '/serial.log', r'^push 3 ok$', lambda l: 'push 3 none')
    return 'one relative pulse gives no push (driver did not pair it)'


def m_tsync_tap(d, n):
    def f(l):
        return re.sub(r'mcu_offset=(-?\d+)', lambda m: 'mcu_offset=%d' % (int(m.group(1)) + 1), l)
    edit_line(d + '/tsync-tap.txt', r'^ok \d+ - k0[3-9].*mcu_offset=', f)
    edit_line(d + '/serial.log', r'^ok \d+ - k0[3-9].*mcu_offset=', f)
    return 'tsync-abi reports another mcu_offset in one push line'


CASES = [
    ('B01-drop-sensor-config', 'sensor-abi', m_drop_config),
    ('B02-sensor-config-rate', 'sensor-abi', m_config_rate),
    ('B03-config-frame-byte', 'sensor-abi', m_config_frame_only),
    ('B04-drop-close-channel', 'sensor-abi', m_drop_close),
    ('B05-duplicate-open', 'cli-imu', m_extra_open),
    ('B06-drop-sensor-event', 'sensor-abi', m_drop_emit),
    ('B07-sensor-tap-not-ok', 'sensor-abi', m_tap_line),
    ('B08-cli-imu-event-line', 'cli-imu', m_cli_event),
    ('B09-timer-background-line', 'sensor-timer', m_timer_bg),
    ('B10-drop-tsync-message', 'tsync-abi', m_drop_ts_msg),
    ('B11-tsync-message-no-ack', 'tsync-abi', m_ts_no_ack),
    ('B12-arm-pulse-vts', 'tsync-abi', m_arm_vts),
    ('B13-relative-pulse-mcu', 'cli-timesync', m_hook_mcu),
    ('B14-relative-pulse-tick', 'cli-timesync', m_hook_tick),
    ('B15-cli-timesync-offset', 'cli-timesync', m_push_value),
    ('B16-cli-timesync-no-push', 'cli-timesync', m_push_none),
    ('B17-tsync-tap-value', 'tsync-abi', m_tsync_tap),
]
EXPECT_PASS = {
    'B09-timer-background-line': 'N7: class B (free-running producer) lines are background, their number '
                                 'depends on timing; s16 checks the events themselves in the guest',
    'B14-relative-pulse-tick': 'N19: tick / vts of a pulse triggered relative to guest time depend on the '
                               "kernel's timing; the push is checked against them by copro-cli --norm",
}


def main():
    keep = '--keep' in sys.argv
    log = LOG
    if '--log' in sys.argv:
        log = os.path.abspath(sys.argv[sys.argv.index('--log') + 1])
    A = S + '/out/b8/final/a'
    B = S + '/out/b8/final/b'
    if '--a' in sys.argv:
        A = os.path.abspath(sys.argv[sys.argv.index('--a') + 1])
    if '--b' in sys.argv:
        B = os.path.abspath(sys.argv[sys.argv.index('--b') + 1])
    out = ['# selftest-b8-mutations.py: base %s/<name> (mutated copy) vs %s/<name>; verdict = '
           'difftest/compare.sh --pair a-b (semantic)' % (os.path.relpath(B, S), os.path.relpath(A, S)), '']
    bad = 0
    for cid, name, fn in CASES:
        d = '%s/out/b8/final/mut/%s' % (S, cid)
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
                 if re.match(r'^(stdout|transcript|exit code|payload_rc|cli|sensor-tap|tsync-tap|boot|latency)\s', l)
                 and ('DIFFERENT' in l or 'FAIL' in l or 'OUT OF BOUND' in l)]
        diffs += [l.strip() for l in r.stdout.split('\n') if re.match(r'^    --- (count|stream) ', l)]
        out.append('%-28s %-13s compare.sh=%-5s expected=%-4s %s | %s%s' % (
            cid, name, verdict, want, 'ok' if ok else 'UNEXPECTED', desc,
            ('  [by design: %s]' % EXPECT_PASS[cid]) if cid in EXPECT_PASS else ''))
        for x in diffs:
            out.append('%30s %s' % ('', x))
        if not keep:
            shutil.rmtree(d, ignore_errors=True)
    if not keep:
        try:
            os.rmdir(S + '/out/b8/final/mut')
        except OSError:
            pass
    out.append('')
    out.append('RESULT: %d/%d cases as expected' % (len(CASES) - bad, len(CASES)))
    open(log, 'w').write('\n'.join(out) + '\n')
    print('\n'.join(out))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
