#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
uallow.py - userspace allow-list for difftest/compare.sh (P3 fix phase, docs/p3-fixes.md).

  uallow.py ALLOW NAME KEY SIDE IN OUT      apply the entries for run NAME, file KEY, SIDE (a|b)
                                            (env UALLOW_PAIR = compare.sh --pair, e.g. a-b)
  uallow.py --check ALLOW                   syntax check (exit 2 on errors)

ALLOW (difftest/userspace-allow.txt): one entry per line, shell-like quoting, '#' comments:
  <name-glob> <key[,key..]> <side a|b> <python regex> map=<TOKEN>|drop [in=<SECTION>]
      [pair=<P>[,<P>..]] reason="..." ref="..."
pair= restricts the entry to those compare.sh --pair labels (side a/b are positions in the
comparison, so an entry written for the a-b and a-c pairs must not apply to b-c).
A line of KEY on SIDE that matches the regex is replaced by '<allowed:TOKEN>' (map) or removed
(drop); with in=SECTION only lines between '-----BEGIN PSL UT SECTION-----' and its END line. Both sides of one difference map to the same token, so the diff stays empty only when
each side shows exactly its documented line. reason and ref (a docs/*.md file or a spec section)
are mandatory. Keys: stdout, abi.results, cli.txt, driver.rc, strace, payload_rc.
The number of applied entries is printed to stderr as 'uallow: KEY SIDE applied N'.
"""
import fnmatch
import os
import re
import shlex
import sys

REF_RE = re.compile(r'(§\s?\d+(\.\d+)*|docs/[\w./-]+\.md)')


def load(path):
    entries = []
    with open(path, encoding='utf-8') as f:
        for no, line in enumerate(f, 1):
            s = line.strip()
            if not s or s.startswith('#'):
                continue
            w = shlex.split(s, comments=True)
            opts = dict(x.split('=', 1) for x in w if re.match(r'^(map|reason|ref|in|pair)=', x))
            args = [x for x in w if not re.match(r'^(map|reason|ref|in|pair)=', x)]
            if len(args) == 5 and args[4] == 'drop':
                opts['drop'] = True
                args = args[:4]
            if len(args) != 4 or args[2] not in ('a', 'b'):
                raise SystemExit('%s:%d: need <name> <keys> <a|b> <regex> map=..|drop' % (path, no))
            if not ('map' in opts or opts.get('drop')):
                raise SystemExit('%s:%d: map=<TOKEN> or drop required' % (path, no))
            if not opts.get('reason', '').strip() or not REF_RE.search(opts.get('ref', '')):
                raise SystemExit('%s:%d: reason= and ref= (docs/*.md or §N) required' % (path, no))
            entries.append({'name': args[0], 'keys': args[1].split(','), 'side': args[2],
                            're': re.compile(args[3]), 'map': opts.get('map'),
                            'drop': bool(opts.get('drop')), 'line': no,
                            'in': opts.get('in'),
                            'pair': opts['pair'].split(',') if opts.get('pair') else None})
    return entries


def main(argv):
    if len(argv) == 2 and argv[0] == '--check':
        load(argv[1])
        return 0
    if len(argv) != 6:
        sys.stderr.write(__doc__)
        return 2
    allow, name, key, side, src, dst = argv
    pair = os.environ.get('UALLOW_PAIR', '')
    ents = [e for e in load(allow) if fnmatch.fnmatchcase(name, e['name']) and
            key in e['keys'] and e['side'] == side and
            (e['pair'] is None or pair in e['pair'])]
    with open(src, encoding='latin-1') as f:
        lines = f.read().split('\n')
    trail = lines and lines[-1] == ''
    if trail:
        lines = lines[:-1]
    out, n, sect = [], 0, None
    for ln in lines:
        m = re.match(r'^-----(BEGIN|END) PSL UT (\S+)-----$', ln)
        if m:
            sect = m.group(2) if m.group(1) == 'BEGIN' else None
            out.append(ln)
            continue
        hit = next((e for e in ents if (e['in'] is None or e['in'] == sect) and
                    e['re'].search(ln)), None)
        if hit is None:
            out.append(ln)
            continue
        n += 1
        if not hit['drop']:
            out.append('<allowed:%s>' % hit['map'])
    with open(dst, 'w', encoding='latin-1') as f:
        f.write('\n'.join(out) + ('\n' if trail or out else ''))
    sys.stderr.write('uallow: %s %s applied %d\n' % (key, side, n))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
