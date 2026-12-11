#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# b6-hdma-demo.sh - stage B6, reference configuration a: stock GKI kernel + the 13 modules of the
# P0 run + the stock copro_hdma.ko (run-stock.sh --hdma) + our test client
# stock/hdma-test/psl_copro_hdma_test.ko on vivian-ep with the HDMA engine, deterministic recipe
# (--icount). The test client drives the exported transfer API of the stock module (step H1 and
# the transfer scenarios of docs/b6-hdma-spec.md section 6.2); the Vivian side is prepared and
# checked through the model's x-hdma-* hooks (scenario file) and the transcript.
#
#   stock/bringup/b6-hdma-demo.sh [--log NAME] [--rep2] [--script FILE] [run-stock options]
#
#   --log NAME     logs/<NAME>.log (default b6-hdma-demo-a); work dir out/b6/demo/<NAME>
#   --rep2         second run of the same recipe: logs/<NAME>-rep2.log, and the transcript must
#                  be byte-identical to the first run's (run it after the first)
#   --script FILE  command script for the payload (default: the one generated below)
# Other options go to run-stock.sh (e.g. --topo 2, --device-props hdma-delay-us=2000).
#
# Verdict PASS needs: psl-init: done, every module loaded, "copro_hdma_state=1", every result
# line of the test client with rc=0 and match=1, and - checked here after the run - one
# "D hdma done st=done crc=" line per transfer whose crc equals the crc the client reported
# (the model moved exactly the bytes the AP sees), plus no unexpected X hdma line.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../../env.sh
source "$HERE/../../env.sh"

LOGN=b6-hdma-demo-a REP2=0 SCRIPT="" REST=()
while [ $# -gt 0 ]; do
  case "$1" in
    --log) LOGN=$2; shift 2 ;;
    --rep2) REP2=1; shift ;;
    --script) SCRIPT=$2; shift 2 ;;
    -h|--help) sed -n '3,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) REST+=("$1"); shift ;;
  esac
done
KO=$OUT_DIR/b6/hdma-test/psl_copro_hdma_test/psl_copro_hdma_test.ko
SRC=$STAGEB_DIR/stock/hdma-test/psl_copro_hdma_test/psl_copro_hdma_test.c
if [ ! -f "$KO" ] || [ "$SRC" -nt "$KO" ]; then
  bash "$STAGEB_DIR/stock/hdma-test/build.sh" >&2
fi

# Vivian-side addresses, all inside hdma_transfer (V:0x2_10b0_0000, 0x150_0000)
V_A2V=0x210b00000      # AP -> Vivian target of the single / multi-element transfers
V_V2A=0x210b40000      # Vivian -> AP source, pre-filled by the scenario file
V_SEG=0x210b80000      # segmented transfers (3 x 0x2000)
V_PAR=0x211400000      # concurrent transfers (6 x 0x10000; above the 6 MiB transfer at V_A2V+0x100000)
NAME=$LOGN; [ "$REP2" = 0 ] || NAME=$LOGN-rep2
W=$OUT_DIR/b6/demo/$NAME
PL=$W/payload
rm -rf "$PL"; mkdir -p "$PL"
cp "$HERE/../hdma-test/payload/run.sh" "$PL/run.sh"

# The model fills the Vivian side of the two Vivian -> AP transfers before the payload runs
# (virtual time; the payload starts around 2.9 s of guest time).
# (the "par" step below runs 6 threads: thread i uses $V_PAR + i * 0x10000 with seed 5 + i and
# direction 1 + (i & 1), so the three Vivian -> AP threads 1, 3, 5 need their source filled too)
{
  echo "200 x-hdma-fill $V_V2A 0x1000 12"
  echo "210 x-hdma-fill $((V_V2A + 0x10000)) 0x8000 13"
  for i in 1 3 5; do
    echo "$((220 + i)) x-hdma-fill $((V_PAR + i * 0x10000)) 0x4000 $((5 + i))"
  done
} > "$W/scenario"

if [ -n "$SCRIPT" ]; then
  cp "$SCRIPT" "$PL/script"
else
  cat > "$PL/script" <<EOF
say H2 single element AP -> Vivian (4 KiB kmalloc)
cmd xfer 1 $V_A2V 0x1000 1
say H3 single element Vivian -> AP (4 KiB kmalloc)
cmd xfer 2 $V_V2A 0x1000 12
say H4 scatter-gather AP -> Vivian (64 KiB vmalloc) and Vivian -> AP (32 KiB vmalloc)
cmd xfer 1 $((V_A2V + 0x10000)) 0x10000 2 v
cmd xfer 2 $((V_V2A + 0x10000)) 0x8000 13 v
say H4b large scatter-gather AP -> Vivian (6 MiB vmalloc)
cmd xfer 1 $((V_A2V + 0x100000)) 0x600000 3 v
say segmented: one channel, three remote addresses
cmd seg 1 $V_SEG 0x2000 4 3
say H6/H7 concurrent transfers, both directions, more requests than channels
cmd par 6 3 $V_PAR 0x4000 5
EOF
fi

cd "$STAGEB_DIR"
set +e
bash stock/bringup/run-stock.sh --icount --hdma-test "$KO" --payload "$PL" --log "$NAME" \
  --workdir "$W/work" --timeout 900 --device-props "scenario=$(printf '/stageb/%s' "${W#"$STAGEB_DIR"/}")/scenario" \
  --expect 'b6-hdma: copro_hdma_state=1' --expect 'b6-hdma: done uptime=' ${REST[@]+"${REST[@]}"}
rc=$?
set -e
LOG=$LOG_DIR/$NAME.log
T=$W/work/$NAME.transcript

# ---- after the run: client results vs the model's transcript
python3 - "$LOG" "$T" "$LOG_DIR/$LOGN.check.txt" "$REP2" "$LOG_DIR/$LOGN.transcript.sha256" <<'PY'
import re, sys, hashlib, os
log, tr, out, rep2, shafile = sys.argv[1:6]
res = [m.groupdict() for m in re.finditer(
    r'^psl_copro_hdma_test: id=(?P<id>\d+) op=(?P<op>\w+) dir=(?P<dir>\d+) remote=(?P<remote>0x\w+)'
    r' len=(?P<len>0x\w+) seed=(?P<seed>\d+) buf=(?P<buf>\w) rc=(?P<rc>-?\d+) crc=(?P<crc>0x\w+)'
    r' exp=(?P<exp>0x\w+) match=(?P<match>\d)$',
    open(log, errors='replace').read(), re.M)]
lines = open(tr, errors='replace').read().splitlines()
done = [dict(t.split('=', 1) for t in l.split()[4:]) for l in lines
        if ' D hdma done ' in l]
xbad = [l for l in lines if ' X hdma ' in l and ' ap-wrote-local-chan ' not in l]
fail = []
if not res:
    fail.append('no result line of the test client in the log')
for r in res:
    if r['rc'] != '0' or r['match'] != '1':
        fail.append(f"client id={r['id']}: rc={r['rc']} match={r['match']}")
crcs_c = sorted(r['crc'] for r in res)
crcs_m = sorted(d['crc'] for d in done if d.get('st') == 'done')
if crcs_c != crcs_m:
    fail.append(f'crc multiset differs: client {crcs_c} vs model {crcs_m}')
if any(d.get('st') != 'done' for d in done):
    fail.append('an aborted transfer: ' + str([d for d in done if d.get("st") != "done"]))
if xbad:
    fail.append('unexpected X hdma lines: ' + str(xbad[:5]))
sha = hashlib.sha256(open(tr, 'rb').read()).hexdigest()
with open(out, 'a' if rep2 == '1' else 'w') as f:
    f.write(f'# b6-hdma-demo check {"rep2" if rep2 == "1" else "run 1"} {tr}\n')
    f.write(f'transfers: client {len(res)} results, model {len(done)} done lines\n')
    f.write(f'crc multiset: {"EQUAL" if crcs_c == crcs_m else "DIFFERENT"} ({len(crcs_c)} values)\n')
    f.write(f'transcript sha256 {sha}\n')
    if rep2 == '1':
        old = open(shafile).read().strip() if os.path.exists(shafile) else ''
        same = old == sha
        f.write(f'determinism vs run 1 ({old[:16]}...): {"BYTE-IDENTICAL" if same else "DIFFERENT"}\n')
        if not same:
            fail.append('rep2 transcript differs from run 1')
    else:
        open(shafile, 'w').write(sha + '\n')
    for x in fail:
        f.write('FAIL: ' + x + '\n')
    f.write('b6-hdma-demo: ' + ('PASS' if not fail else 'FAIL') + '\n')
print(open(out).read().rstrip())
sys.exit(1 if fail else 0)
PY
crc=$?
[ "$rc" = 0 ] || die "run FAILED (rc=$rc), see $LOG"
[ "$crc" = 0 ] || die "post-run check FAILED, see $LOG_DIR/$LOGN.check.txt"
log "b6-hdma-demo: PASS ($LOG, $LOG_DIR/$LOGN.check.txt)"
