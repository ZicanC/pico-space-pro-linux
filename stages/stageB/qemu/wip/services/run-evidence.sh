#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Evidence runs of the SERVICES layer (vivian-literpc, -svc-tracking, -svc-simctl, -lq).
#
#   qemu/wip/services/run-evidence.sh mock|int|full|main|all
#
#   mock  private overlay qemu/wip/services/overlay: services + rpmsg mock (VIRTIO's
#         mock/vivian-rpmsg-mock.c) + svcmock vspace/ipc; svc-unit + both qtests
#   int   pre-merge integration: current main overlay (CORE + VIRTIO merged, 2026-12-10
#         19:50 EST) + the services, no mocks, private volume; both qtests, qtest-skel and
#         the stock-kernel difftest scenario (out/userspace/payload/scenario) twice
#   full  same on CORE's work in progress (qemu/wip/core/overlay's
#         {types,ep,log,hooks,vspace,dw,mbox,ipc,pm}); optional
#   main  the main overlay after the merge (default volume): build, qtest-skel, svc-unit,
#         both qtests (CORE parts are still stubs there: failures are expected and listed)
#
# Private builds use volume psl-stageb-qemu-services (re-cloned when missing). Logs:
# logs/p1-dm-services-*.log. Transcripts: out/p1-dm-services/.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STAGEB="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=../../../env.sh
source "$STAGEB/env.sh"
cd "$STAGEB"
VOL=psl-stageb-qemu-services
SVC_FILES="vivian-literpc vivian-svc-tracking vivian-svc-simctl vivian-lq"
CORE_MODS="types ep log hooks vspace dw mbox ipc pm"
WIPV=qemu/wip/services/overlay/hw/misc/vivian

ensure_vol() {
  docker volume inspect "$VOL" >/dev/null 2>&1 || qemu/build-qemu.sh clone "$VOL"
}

manifest() {    # manifest <overlay dir> -> sha256 of every vivian source
  (cd "$1/hw/misc/vivian" && find . -type f \( -name '*.c' -o -name '*.h' -o -name meson.build \) \
     | sort | xargs shasum -a 256)
}

build() {       # build <overlay> <log name>
  local ovl=$1 name=$2
  ensure_vol
  { echo "# overlay $ovl ($(date -u +%FT%TZ))"; manifest "$ovl" | sed 's/^/# /'; } \
    > "logs/p1-dm-services-$name-manifest.log"
  QEMU_VOLUME=$VOL QEMU_OVERLAY="$ovl" QEMU_BUILD_LOG="logs/p1-dm-services-$name.log" \
    qemu/build-qemu.sh
  if grep -q 'warning:' "logs/p1-dm-services-$name.log"; then
    die "compiler warnings in logs/p1-dm-services-$name.log"
  fi
}

qtests() {      # qtests <suffix> [volume]
  local suf=$1 vol=${2:-$VOL} t rc=0
  for t in literpc lq; do
    QEMU_VOLUME=$vol python3 "qemu/test/qtest-vivian-$t.py" \
      > "logs/p1-dm-services-qtest-$t-$suf.log" 2>&1 || rc=1
    tail -n 1 "logs/p1-dm-services-qtest-$t-$suf.log"
  done
  return $rc
}

snapshot() {    # snapshot <dir> with-core|svcmock
  local dir=$1 kind=$2 v m x f
  rm -rf "$dir"
  cp -a qemu/overlay "$dir"
  v=$dir/hw/misc/vivian
  for f in $SVC_FILES; do cp "$WIPV/$f.c" "$WIPV/$f.h" "$v/"; done
  if [ "$kind" = with-core ]; then
    for m in $CORE_MODS; do
      for x in c h; do
        [ -f "qemu/wip/core/overlay/hw/misc/vivian/vivian-$m.$x" ] &&
          cp "qemu/wip/core/overlay/hw/misc/vivian/vivian-$m.$x" "$v/"
      done
    done
  elif [ "$kind" = svcmock ]; then
    cp -a "$WIPV/svcmock" "$v/"
    python3 - "$v/meson.build" <<'EOF'
import sys
p = sys.argv[1]
s = open(p).read()
for a, b in (("'vivian-vspace.c',", "'svcmock/vivian-vspace-svcmock.c',  # PRIVATE preview"),
             ("'vivian-ipc.c',", "'svcmock/vivian-ipc-svcmock.c',     # PRIVATE preview")):
    assert a in s, a
    s = s.replace(a, b)
open(p, "w").write(s)
EOF
  fi
}

stock_scenario() {  # stock_scenario <log name>
  local name=$1
  cp out/userspace/work/p1-userspace-a-scenario/modules.list \
     out/p1-dm-services/stock-scenario.modules.list 2>/dev/null || true
  sed -i.bak 's#/stageb/out/userspace/work/[^/]*/psl_copro_testctl.ko#/stageb/out/drivers/stock/psl_copro_testctl/psl_copro_testctl.ko#' \
     out/p1-dm-services/stock-scenario.modules.list && rm -f out/p1-dm-services/stock-scenario.modules.list.bak
  stock/bringup/run-stock.sh --icount --qemu-volume "$VOL" --payload out/userspace/payload/scenario \
    --modules out/p1-dm-services/stock-scenario.modules.list \
    --append 'psl.ut.wait=120 psl.ut.variant=static psl.ut.strace=1' --wait 20 \
    --log "$name" --workdir "out/p1-dm-services/$name" \
    --transcript "logs/$name.transcript" --timeout 900 \
    --expect 'diff exit status 0' --expect 'step6 call ret=0 reply=reply:echo:mis-morf-olleh'
}

run_mock() {
  build qemu/wip/services/overlay build-mock
  SVCU_OVERLAY=qemu/wip/services/overlay SVCU_LOG=logs/p1-dm-services-svcunit.log \
    qemu/test/svc-unit/run.sh > /dev/null
  tail -n 1 logs/p1-dm-services-svcunit.log
  qtests mock
}

run_int() {
  local rc=0
  mkdir -p out/p1-dm-services
  snapshot qemu/wip/services/overlay-int none
  build qemu/wip/services/overlay-int build-int
  qtests int || rc=1
  QEMU_VOLUME=$VOL python3 qemu/test/qtest-skel.py > logs/p1-dm-services-skel-int.log 2>&1 || true
  tail -n 2 logs/p1-dm-services-skel-int.log
  scenario_pair p1-dm-services-stock-scenario-int || rc=1
  return $rc
}

scenario_pair() {   # scenario_pair <log name>: two stock runs, must be byte-identical
  local n=$1
  stock_scenario "$n" || return 1
  stock_scenario "$n-b" || return 1
  if diff <(grep -av -e '^# ' -e '^\[bringup\]' "logs/$n.log") \
          <(grep -av -e '^# ' -e '^\[bringup\]' "logs/$n-b.log") > /dev/null &&
     cmp -s "logs/$n.transcript" "logs/$n-b.transcript"; then
    echo "stock scenario $n: two runs byte-identical (serial log and transcript)"
  else
    echo "stock scenario $n: runs differ"; return 1
  fi
}

run_full() {
  mkdir -p out/p1-dm-services
  snapshot qemu/wip/services/overlay-full with-core
  build qemu/wip/services/overlay-full build-fullpreview
  qtests fullpreview
  scenario_pair p1-dm-services-stock-scenario-fullpreview
}

run_main() {
  local rc=0
  { echo "# main overlay ($(date -u +%FT%TZ))"; manifest qemu/overlay | sed 's/^/# /'; } \
    > logs/p1-dm-services-main-manifest.log
  QEMU_BUILD_LOG=logs/p1-dm-services-main-build.log qemu/build-qemu.sh || return 1
  python3 qemu/test/qtest-skel.py > logs/p1-dm-services-skel-main.log 2>&1 || true
  tail -n 2 logs/p1-dm-services-skel-main.log
  if [ -f qemu/wip/core/qtest-skel.py ]; then     # CORE's adapted copy (proposed replacement)
    python3 qemu/wip/core/qtest-skel.py > logs/p1-dm-services-skel-adapted-main.log 2>&1 || true
    tail -n 2 logs/p1-dm-services-skel-adapted-main.log
  fi
  SVCU_LOG=logs/p1-dm-services-svcunit-main.log qemu/test/svc-unit/run.sh > /dev/null || rc=1
  tail -n 1 logs/p1-dm-services-svcunit-main.log
  qtests main psl-stageb-qemu || rc=1
  return $rc
}

case "${1:-}" in
  mock) run_mock ;;
  int) run_int ;;
  full) run_full ;;
  main) run_main ;;
  all) run_mock; run_int ;;
  *) sed -n '3,18p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
