#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# run-all.sh - run every device-model test against one QEMU build volume (P3, owner ref-a):
#   the 8 qtests (qtest-skel, qtest-vivian-{iatu,mbox,ipc,hooks,literpc,lq}, qtest-vivian-virtio
#   in both kick modes, qtest-vivian-selfdma (P3 fix A1), qtest-vivian-sensor and qtest-vivian-tsync
#   (stage B8), qtest-vivian-hdma (stage B6), qtest-vivian-pose (stage B10 pose properties),
#   qtest-vivian-frame (stage B11 frame tap)),
#   the host unit tests svc-unit/run.sh and tools-selftest/selftest.py.
#
#   QEMU_VOLUME=psl-stageb-qemu qemu/test/run-all.sh LOG_PREFIX [JOBS]
#
# Logs: logs/<LOG_PREFIX>-<test>.log, summary logs/<LOG_PREFIX>-summary.log (one PASS/FAIL line
# per test with its check count). Transcripts: out/p3/a/qtest/ (qtests write there; each qtest
# runs its scenario twice and checks that the transcripts are byte-identical).
# JOBS = parallel qtest containers (default 3; the Docker VM is shared).
# Exit status 0 when every test passed, 1 otherwise.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../.." && pwd)"
PFX=${1:?usage: run-all.sh LOG_PREFIX [JOBS]}
JOBS=${2:-3}
VOL=${QEMU_VOLUME:-psl-stageb-qemu}
export QEMU_VOLUME=$VOL
# shellcheck source=../../env.sh
source "$S/env.sh"
set +e                      # env.sh turns on -e; this runner collects failures instead of stopping at the first
# 对一个 Docker 卷里的 QEMU 跑：默认只打印原生的做法；PSL_STAGEB_RUNNER=docker（CI）才运行。下面的 docker 经 env.sh 的 docker()
stageb_docker_gate "python3 qemu/test/run-native.py ${PFX}（同一份测试清单，对原生构建的 out/macos/qemu-system-aarch64）" \
  "主机单测 tools-selftest：python3 qemu/test/tools-selftest/selftest.py（宿主 Python）" \
  "主机单测 svc-unit（SERVICES，ASan + UBSan）没有不用 Docker 的版本（.github/scripts/stageb-ci.sh svc-unit 也是 debian:trixie 容器）"
L=$S/logs
SUM=$L/$PFX-summary.log

tests=(skel:qtest-skel.py iatu:qtest-vivian-iatu.py mbox:qtest-vivian-mbox.py
       ipc:qtest-vivian-ipc.py hooks:qtest-vivian-hooks.py literpc:qtest-vivian-literpc.py
       lq:qtest-vivian-lq.py "virtio-ring:qtest-vivian-virtio.py --kick=ring"
       "virtio-hook:qtest-vivian-virtio.py --kick=hook" selfdma:qtest-vivian-selfdma.py
       sensor:qtest-vivian-sensor.py tsync:qtest-vivian-tsync.py hdma:qtest-vivian-hdma.py
       pose:qtest-vivian-pose.py frame:qtest-vivian-frame.py eyes:qtest-vivian-eyes.py vst:qtest-vivian-display.py
       replay:qtest-vivian-replay.py camsim:qtest-vivian-camsim.py live:qtest-vivian-live.py
       timing:qtest-vivian-timing.py)

{
  echo "# run-all.sh $PFX  $(date -u +%FT%TZ)  volume $VOL"
  docker run --rm -v "$VOL:/q:ro" psl-stageb-base:1 sh -c \
    'b=/q/install/bin/qemu-system-aarch64; echo "# qemu binary sha256 $(sha256sum $b | cut -c1-64) built $(date -u -r $b +%FT%TZ)"' 2>/dev/null
  echo "# overlay tree sha256 $(cd "$S/qemu/overlay" && find . -type f | LC_ALL=C sort | xargs shasum -a 256 | shasum -a 256 | cut -c1-64)"
} > "$SUM"

run_one() {
  local name=${1%%:*} cmd=${1#*:} log
  log=$L/$PFX-$name.log
  # shellcheck disable=SC2086
  (cd "$S" && python3 qemu/test/$cmd) > "$log" 2>&1
  echo "rc=$?" >> "$log"
}

pids=()
for t in "${tests[@]}"; do
  run_one "$t" &
  pids+=($!)
  while [ "$(jobs -rp | wc -l)" -ge "$JOBS" ]; do sleep 2; done
done
bash "$HERE/svc-unit/run.sh" > "$L/$PFX-svcunit.log" 2>&1; echo "rc=$?" >> "$L/$PFX-svcunit.log"
# the vendored simulator headers must still match simulator/backend (M4 replay)
bash "$S/scripts/replay-vendor.sh" check > "$L/$PFX-replay-vendor.log" 2>&1
echo "rc=$?" >> "$L/$PFX-replay-vendor.log"
python3 "$HERE/tools-selftest/selftest.py" > "$L/$PFX-tools-selftest.log" 2>&1
echo "rc=$?" >> "$L/$PFX-tools-selftest.log"
wait

fail=0
for t in "${tests[@]}" svcunit: tools-selftest: replay-vendor:; do
  name=${t%%:*}
  log=$L/$PFX-$name.log
  verdict=$(grep -E -a ': (PASS|FAIL)$|checks passed|checks, [0-9]+ failed|^# [0-9]+ checks|PASS|FAIL' "$log" | tail -n 2 | tr '\n' ' ')
  rc=$(grep -a '^rc=' "$log" | tail -n1)
  if [ "$rc" = rc=0 ]; then st=PASS; else st=FAIL; fail=1; fi
  printf '%-14s %s  %s  %s\n' "$name" "$st" "$rc" "$verdict" >> "$SUM"
done
echo "overall: $([ $fail = 0 ] && echo PASS || echo FAIL)" >> "$SUM"
cat "$SUM"
exit $fail
