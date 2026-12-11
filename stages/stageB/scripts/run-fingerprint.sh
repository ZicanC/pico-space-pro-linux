#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# run-fingerprint.sh - content fingerprint of P3 run directories (owner: finalize, used by run-all.sh
# to show whether a re-run reproduced the existing evidence byte for byte).
#
#   scripts/run-fingerprint.sh CFG NAME...         print '<sha256-16>  <cfg>/<name>[/rerun]/<file>'
#   scripts/run-fingerprint.sh --compare OLD NEW   compare two fingerprint files (model.txt, the input
#                                                  identity of a run, is listed but not compared)
#
# CFG is a, b or c (run dirs out/p3/<cfg>/<name>/ and their rerun/). Fingerprinted: the serial log
# body (without the '# ' header and the '[bringup]' trailer, which carry dates, wall times and log
# names), kernel.txt without its '# ' header line, the transcript and every extracted result file. Not fingerprinted (they name the log
# prefix, dates or the snapshot time): summary.txt, extract.txt, run.args, inputs.txt,
# modules.list, determinism.txt, MODEL_VERSION, hidden work dirs.
set -uo pipefail
S="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SKIP='^(summary\.txt|extract\.txt|run\.args|inputs\.txt|modules\.list|determinism\.txt|MODEL_VERSION)$'

fp_dir() {   # dir label
  local d=$1 l=$2 f h
  [ -d "$d" ] || { echo "MISSING           $l/"; return; }
  for f in $(cd "$d" && find . -maxdepth 1 -type f | sed 's#^\./##' | LC_ALL=C sort); do
    [[ "$f" =~ $SKIP ]] && continue
    if [ "$f" = serial.log ]; then
      h=$(grep -av -e '^# ' -e '^\[bringup\]' "$d/$f" | shasum -a 256 | cut -c1-16)
    elif [ "$f" = kernel.txt ]; then   # header line names the log
      h=$(grep -av '^# ' "$d/$f" | shasum -a 256 | cut -c1-16)
    else
      h=$(shasum -a 256 "$d/$f" | cut -c1-16)
    fi
    echo "$h  $l/$f"
  done
}

if [ "${1:-}" = --compare ]; then
  old=${2:?OLD} new=${3:?NEW}
  python3 -I - "$old" "$new" <<'EOF'
import sys
def load(p):
    d = {}
    for line in open(p):
        line = line.rstrip('\n')
        if '  ' in line:
            h, f = line.split('  ', 1); d[f] = h
    return d
# model.txt holds input identity (overlay / MODEL_VERSION / payload-manifest hashes), not results
IGNORE = ('model.txt',)
a, b = load(sys.argv[1]), load(sys.argv[2])
a = {f: h for f, h in a.items() if not f.endswith(IGNORE)}
b = {f: h for f, h in b.items() if not f.endswith(IGNORE)}
common = [f for f in a if f in b]
same = [f for f in common if a[f] == b[f] and a[f] != 'MISSING']
diff = [f for f in common if a[f] != b[f]]
oa = [f for f in a if f not in b]; ob = [f for f in b if f not in a]
print(f"reproduction: {len(same)}/{len(a)} files identical to the previous run, {len(diff)} different, "
      f"{len(oa)} only before, {len(ob)} only now")
for f in diff[:40]: print(f"  DIFFERENT  {f}")
for f in oa[:20]: print(f"  ONLY-BEFORE {f}")
for f in ob[:20]: print(f"  ONLY-NOW    {f}")
print("reproduction verdict: " + ("BYTE-IDENTICAL" if not diff and not oa and not ob and a else "DIFFERS"))
EOF
  exit 0
fi

cfg=${1:?usage: run-fingerprint.sh CFG NAME... | --compare OLD NEW}; shift
for n in "$@"; do
  fp_dir "$S/out/p3/$cfg/$n" "$cfg/$n"
  fp_dir "$S/out/p3/$cfg/$n/rerun" "$cfg/$n/rerun"
done
