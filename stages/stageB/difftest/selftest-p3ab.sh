#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# selftest-p3ab.sh - acceptance self-test of the P3 userspace normalisation (difftest/payload-norm.py
# rules U1-U5 used by difftest/compare.sh; docs/p3-diff.md section 3): the normalisation must remove
# only configuration identity and timing artefacts, every real difference must still be reported.
# Owner: p3-ab.
#
#   difftest/selftest-p3ab.sh
#
# Fixtures: copies of the real configuration (b) run dirs out/p3/b/{cli,abi-common} with ONE
# injected change each (in serial.log AND the extracted file, as a real run would show it), under
# out/p3/ab/selftest/<case>/; each is compared against the (a) reference with compare.sh and the
# exit status and the section verdict are checked. Log: logs/p3-ab-selftest.log
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../env.sh
source "$HERE/../env.sh"
CMP="$HERE/compare.sh"
A=$OUT_DIR/p3/a B=$OUT_DIR/p3/b T=$OUT_DIR/p3/ab/selftest
LOG=${SELFTEST_LOG:-$LOG_DIR/p3-ab-selftest.log}
rm -rf "$T"; mkdir -p "$T"
fail=0 n=0
echo "# selftest-p3ab.sh $(date -u +%FT%TZ) compare.sh $(shasum -a 256 "$CMP" | cut -c1-16) payload-norm.py $(shasum -a 256 "$HERE/payload-norm.py" | cut -c1-16)" > "$LOG"

fixture() {   # case src-run-name -> copy of out/p3/b/<src> without rerun/ and .work
  local c=$1 src=$2
  mkdir -p "$T/$c"
  (cd "$B/$src" && find . -maxdepth 1 -type f -exec cp {} "$T/$c/" \;)
  [ -f "$T/$c/$src.transcript" ] || die "fixture $c: no transcript"
}
# subst case FILE... -- perl expression applied to every FILE of the fixture
subst() {
  local c=$1 expr=$2; shift 2
  local f
  for f in "$@"; do
    cp "$T/$c/$f" "$T/$c/.$f.orig"
    perl -0pi -e "$expr" "$T/$c/$f"
    ! cmp -s "$T/$c/$f" "$T/$c/.$f.orig" || die "fixture $c: injection changed nothing in $f"
    rm -f "$T/$c/.$f.orig"
  done
}
# check case want-exit 'grep pattern that must be in the report' a-run [compare options]
check() {
  local c=$1 want=$2 pat=$3 arun=$4; shift 4
  n=$((n + 1))
  set +e
  bash "$CMP" --pair a-b "$@" "$A/$arun" "$T/$c" > "$T/$c.report" 2>&1
  local rc=$?
  set -e
  local ok=1
  [ "$rc" = "$want" ] || ok=0
  grep -qE "$pat" "$T/$c.report" || ok=0
  {
    echo
    echo "######## $c: expect exit $want and /$pat/"
    grep -E '^(stdout|exit code|strace|abi results|cli|env \(info\)|transcript|verdict)' "$T/$c.report" | sed 's/^/  /' || true
    { grep -E '^ +[-+][^-+]' "$T/$c.report" | grep -v 'regs.mbx' | head -6 | sed 's/^/  | /'; } || true
    echo "# $([ "$ok" = 1 ] && echo PASS || echo FAIL) (exit $rc)"
  } >> "$LOG"
  [ "$ok" = 1 ] || fail=1
  log "$([ "$ok" = 1 ] && echo PASS || echo FAIL) $c (exit $rc, want $want)"
}

# 0. unmodified copies: PASS
fixture c0-cli cli;               check c0-cli 0 '^verdict: PASS' cli
fixture c0-abi abi-common;        check c0-abi 0 '^verdict: PASS' abi-common
# 1. U5 keeps the pose spacing: the 10th pose 1 ms late -> DIFFERENT
fixture u5-interval cli
subst u5-interval 's/^(ts=)(\d+)( pos=\(-1\.6000  0\.0090 )/$1.($2+1000000).$3/me' serial.log cli.txt
check u5-interval 1 '^cli +DIFFERENT' cli
# 2. pose value changed (U5 touches ts only) -> DIFFERENT
fixture u5-value cli
subst u5-value 's/pos=\(-1\.6000  0\.0100  0\.0995\)/pos=(-1.6000  0.0100  0.0996)/' serial.log cli.txt
check u5-value 1 '^cli +DIFFERENT' cli
# 3. one pose line missing -> DIFFERENT
fixture u5-missing cli
subst u5-missing 's/^ts=\d+ pos=\(-1\.6000  0\.0208  0\.0978\)[^\n]*\n//m' serial.log cli.txt
check u5-missing 1 '^cli +DIFFERENT' cli
# 4. a constant time offset on every pose (the real a/b artefact, +5 s) -> still PASS
fixture u5-offset cli
subst u5-offset 's/^ts=(\d+)/"ts=".($1+5000000000)/mge' serial.log cli.txt
check u5-offset 0 '^verdict: PASS' cli
# 5. U3 masks only the wait time: a device that never appears -> DIFFERENT
fixture u3-notpresent cli
subst u3-notpresent 's/^psl-waitfor: \/dev\/lq present after [0-9.]+ s$/psl-waitfor: \/dev\/lq not present after 30 s/m' serial.log
check u3-notpresent 1 '^stdout +DIFFERENT' cli
# 6. U3 keeps the readiness states of the abi prerequisites -> DIFFERENT
fixture u3-prereq abi-common
subst u3-prereq 's/(prerequisites after \d+ ms: literpc=ready litequeue=)ready/${1}missing/' serial.log abi.tap
check u3-prereq 1 '^stdout +DIFFERENT' abi-common
# 7. a TAP result flips to not ok -> stdout and abi results DIFFERENT
fixture tap-notok abi-common
subst tap-notok 's/^ok 13 - lr13 /not ok 13 - lr13 /m' serial.log abi.tap abi.results
check tap-notok 1 '^abi results +DIFFERENT' abi-common
# 8. U4 masks kernel/stack names only: traps=on in the TAP header -> DIFFERENT
fixture u4-traps abi-common
subst u4-traps 's/(# info: abi-tests kernel=\S+ stack=\S+ )traps=off/${1}traps=on/' serial.log abi.tap
check u4-traps 1 '^stdout +DIFFERENT' abi-common
# 9. U1: an ENV-only change is listed (info), not counted
fixture u1-env cli
subst u1-env 's/^devnodes=.*$/devnodes=literpc_ctrl0 lq /m' serial.log env.txt
check u1-env 0 'env \(info\) +DIFFERENT' cli
# 10. an extra line in the abi-tests stderr section -> DIFFERENT
fixture stderr-extra abi-common
subst stderr-extra 's/(-----BEGIN PSL UT ABI-STDERR-----\n)/${1}abi-tests: warning\n/' serial.log
check stderr-extra 1 '^stdout +DIFFERENT' abi-common
# 11. the device transcript still decides (tdiff unchanged): one lq record removed -> DIFFERENT
fixture tr-lq cli
subst tr-lq 's/^\d+ S lq lq op=create name=SlamDataQueue[^\n]*\n//m' cli.transcript
check tr-lq 1 '^transcript +DIFFERENT' cli
# 12. without the normalisation the real a/b pair is not comparable (shows what U1-U5 remove)
fixture raw-cli cli
check raw-cli 1 '^cli +DIFFERENT' cli --no-payload-norm

echo >> "$LOG"
echo "# $n cases, verdict: $([ "$fail" = 0 ] && echo PASS || echo FAIL)" >> "$LOG"
tail -1 "$LOG" >&2
exit "$fail"
