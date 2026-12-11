#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
payload-norm.py - normalise userspace payload output for the P3 cross-configuration comparison
(difftest/compare.sh; docs/p3-diff.md section 3). Owner: p3-ab.

  payload-norm.py stdout IN OUT [--env-out FILE] [--waits-out FILE]
                                                   PSL PAYLOAD section (runs without driver.out)
  payload-norm.py cli    IN OUT                    copro-cli transcript (cli.txt)
  payload-norm.py waits  IN OUT                    only the U3 wait values of IN (any serial log)

Only artefacts of WHICH kernel / driver stack runs and of WHEN the devices came up are removed;
every result line, return code, readiness state, pose value and pose interval is kept.

  U1 (stdout)  the 'UT ENV' section is removed (written to --env-out for an info diff): it is the
               configuration identity (kernel=, stack=, module=, control= debugfs paths, payload
               file hashes) and a /dev snapshot taken BEFORE the payload waits for the devices
               (devnodes=). Runs with driver.out never compare it either (ENV -> env.txt).
  U2 (stdout)  'ut: sha256 <SECTION> <hex> <bytes>' lines are removed: integrity digests of the
               sections, which are themselves compared line by line (the ENV digest differs by U1).
  U3 (stdout)  wait times are masked: 'psl-waitfor: <dev> present after <N> s' -> 'after T s',
               TAP '# info: prerequisites after <N> ms:' -> 'after T ms:', TAP
               '# info: lq17 online again after <N> ms' -> 'after T ms' (fix V7). Virtual time
               from payload start to device readiness depends on the kernel's boot / probe time
               (timing artefact, device-spec 14.3 N2 applied to userspace); the readiness states
               that follow are kept. The masked values are not dropped: --waits-out / 'waits'
               writes them ('<key> <milliseconds>' per line, key = kind + device / case, numbered
               in order of appearance) and compare.sh bounds them against the reference side
               (fix V6: at most reference + 2000 ms and below 90 % of the 30 s wait limit).
  U4 (stdout)  configuration identity inside the abi-tests TAP diagnostics is masked:
               'kernel=<K> stack=<S>' -> 'kernel=K stack=S', 'stall_ctl=<path>' /
               'lq_state_ctl=<path>' -> '<ctl>', '(stack=<S>)' -> '(stack=S)'. debugfs layout is
               an allowed difference (driver-plan 8 item 3); kernel / stack names are what differ
               by definition between configurations.
  U5 (both)    pose timestamps: inside every '$ copro-cli pose' block 'ts=<N>' becomes
               'ts=+<N - N0>' (N0 = first ts of the block). ts is the device V-clock at production
               time; START happens at a different virtual time on each kernel (boot time), so only
               the absolute origin is removed: order, count and the 10 ms spacing are compared.
  U6 (stdout)  stage B8 (docs/b8-integration.md section 3): the sections 'UT SENSOR-ENV' and
               'UT TSYNC-ENV' (module names of the stack, device nodes, guest uptime) and
               'UT SENSOR-STDERR' (sensor-abi's timing notes: 'prerequisites after N ms',
               's17: open failed after N ms', incidental errno notes) are configuration identity
               and timing like U1 / U3: removed from stdout, appended to --env-out under
               '[<SECTION>]' (info diff, not counted). The compared results of those runs are the
               SENSOR-TAP / TSYNC-TAP / CLI sections (byte for byte) and the exit codes.
Exit: 0 ok, 2 usage / unreadable input.
"""
import re
import sys

ENV_BEGIN = '-----BEGIN PSL UT ENV-----'
ENV_END = '-----END PSL UT ENV-----'
# U6 (stage B8): further info-only sections, removed from stdout and appended to --env-out
INFO_SECTIONS = ('SENSOR-ENV', 'TSYNC-ENV', 'SENSOR-STDERR')
INFO_BEGIN = {'-----BEGIN PSL UT %s-----' % n: n for n in INFO_SECTIONS}
SHA_RE = re.compile(r'^ut: sha256 \S+ \S+ \d+$')
WAITFOR_RE = re.compile(r'^(psl-waitfor: \S+ present after )[0-9.]+( s)$')
PREREQ_RE = re.compile(r'^(# info: prerequisites after )\d+( ms:)')
LQ17_RE = re.compile(r'^(# info: lq17 online again after )\d+( ms)$')
WAIT_ANY_RE = re.compile(r'(?:^|: )(?:psl-waitfor: (\S+) present after ([0-9.]+) s$|'
                         r'# info: prerequisites after (\d+) ms:|'
                         r'# info: lq17 online again after (\d+) ms$|'
                         r'driver-native: (\S+ (?:present|gone)) after (\d+) ms$)')
KSTACK_RE = re.compile(r'\bkernel=\S+ stack=\S+')
CTL_RE = re.compile(r'\b(stall_ctl|lq_state_ctl)=\S+')
STACKP_RE = re.compile(r'\(stack=[^)]*\)')
POSE_CMD_RE = re.compile(r'^\$ copro-cli pose\b')
CMD_RE = re.compile(r'^\$ ')
TS_RE = re.compile(r'\bts=(\d+)\b')


def norm_pose(lines):
    out, in_pose, t0 = [], False, None
    for ln in lines:
        if CMD_RE.match(ln):
            in_pose, t0 = bool(POSE_CMD_RE.match(ln)), None
        elif in_pose:
            m = TS_RE.search(ln)
            if m:
                t = int(m.group(1))
                if t0 is None:
                    t0 = t
                ln = ln[:m.start()] + 'ts=+%d' % (t - t0) + ln[m.end():]
        out.append(ln)
    return out


def norm_stdout(lines):
    out, env, in_env, end = [], [], False, ENV_END
    for ln in lines:
        if ln == ENV_BEGIN:
            in_env, end = True, ENV_END
            continue
        if not in_env and ln in INFO_BEGIN:                      # U6
            in_env, end = True, '-----END PSL UT %s-----' % INFO_BEGIN[ln]
            env.append('[%s]' % INFO_BEGIN[ln])
            continue
        if in_env:
            if ln == end:
                in_env = False
            else:
                env.append(ln)
            continue
        if SHA_RE.match(ln):
            continue
        ln = WAITFOR_RE.sub(r'\1T\2', ln)
        ln = PREREQ_RE.sub(r'\1T\2', ln)
        ln = LQ17_RE.sub(r'\1T\2', ln)
        if ln.startswith('# '):
            ln = KSTACK_RE.sub('kernel=K stack=S', ln)
            ln = CTL_RE.sub(r'\1=<ctl>', ln)
            ln = STACKP_RE.sub('(stack=S)', ln)
        out.append(ln)
    return norm_pose(out), env


def waits(lines):
    """U3 values as '<key> <ms>' (key numbered per kind in order of appearance)."""
    out, seen = [], {}
    for ln in lines:
        m = WAIT_ANY_RE.search(ln)
        if not m:
            continue
        if m.group(1):
            kind, ms = 'waitfor:' + m.group(1), int(round(float(m.group(2)) * 1000))
        elif m.group(3):
            kind, ms = 'prereq', int(m.group(3))
        elif m.group(4):
            kind, ms = 'lq17-online', int(m.group(4))
        else:
            kind, ms = 'driver-native:' + m.group(5).replace(' ', ':'), int(m.group(6))
        seen[kind] = seen.get(kind, 0) + 1
        out.append('%s#%d %d' % (kind, seen[kind], ms))
    return out


def main(argv):
    if len(argv) < 3 or argv[0] not in ('stdout', 'cli', 'waits'):
        sys.stderr.write(__doc__)
        return 2
    mode, src, dst = argv[0], argv[1], argv[2]
    env_out = waits_out = None
    rest = argv[3:]
    while rest:
        if len(rest) >= 2 and rest[0] == '--env-out':
            env_out = rest[1]
        elif len(rest) >= 2 and rest[0] == '--waits-out':
            waits_out = rest[1]
        else:
            sys.stderr.write('payload-norm.py: bad arguments\n')
            return 2
        rest = rest[2:]
    try:
        with open(src, encoding='latin-1') as f:
            text = f.read()
    except OSError as e:
        sys.stderr.write('payload-norm.py: %s\n' % e)
        return 2
    lines = text.split('\n')
    trail = lines and lines[-1] == ''
    if trail:
        lines = lines[:-1]
    if mode == 'waits':
        w = waits(lines)
        with open(dst, 'w', encoding='latin-1') as f:
            f.write('\n'.join(w) + ('\n' if w else ''))
        return 0
    if waits_out:
        w = waits(lines)
        with open(waits_out, 'w', encoding='latin-1') as f:
            f.write('\n'.join(w) + ('\n' if w else ''))
    if mode == 'stdout':
        out, env = norm_stdout(lines)
        if env_out:
            with open(env_out, 'w', encoding='latin-1') as f:
                f.write('\n'.join(env) + ('\n' if env else ''))
    else:
        out = norm_pose(lines)
    with open(dst, 'w', encoding='latin-1') as f:
        f.write('\n'.join(out) + ('\n' if trail or out else ''))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
