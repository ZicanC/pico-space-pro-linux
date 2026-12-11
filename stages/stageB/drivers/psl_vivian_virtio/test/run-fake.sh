#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0
#
# run-fake.sh - runtime test of psl_vivian_virtio (B3) + the rpmsg bus driver
# WITHOUT the vivian-ep device model: test/fake/psl_vvfake.ko stands in for
# psl_vivian_pci + psl_vivian_mbox + a minimal Vivian remote.
#
#   test/run-fake.sh mainline [--variant base|debug] [runner options...]
#   test/run-fake.sh stock [runner options...]
#
# Builds (into out/drivers/test-drv-virtio/fake-<target>[-debug]/):
#   psl_vvfake.ko, psl_vivian_virtio.ko built again from the same sources
#   against psl_vvfake's Module.symvers (TEST build), rpmsg_echo (static),
#   payload = test/payload-fake/run.sh + rpmsg_echo + the rpmsg bus driver
#   (mainline: out/drivers/mainline[-debug]/psl_virtio_rpmsg_bus.ko from
#   drivers/build.sh; stock: the signed /fwfs/system_dlkm virtio_rpmsg_bus.ko,
#   copied below out/ only) + a copy of the test psl_vivian_virtio.ko.
# Runs stock/bringup/run-{mainline,stock}.sh --icount --no-device with module
# list rpmsg_ns, psl_vvfake, psl_vivian_virtio (the bus driver is loaded later
# by the payload: late-load path first). Verdict: the runner's PASS rules +
# "VVTEST-RESULT: PASS". Log: logs/p1-drv-virtio-fake-<target>[-debug].log.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=../../../env.sh
source "$S/env.sh"

[ $# -ge 1 ] || { sed -n '3,22p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 2; }
TARGET=$1; shift
VARIANT=base
if [ "${1:-}" = --variant ]; then VARIANT=$2; shift 2; fi
case "$TARGET/$VARIANT" in mainline/base|mainline/debug|stock/base) ;; *) die "bad target/variant $TARGET/$VARIANT" ;; esac
NAME=fake-$TARGET$([ "$VARIANT" = debug ] && echo -debug || true)
W=$OUT_DIR/drivers/test-drv-virtio/$NAME
DRV=$S/drivers
rm -rf "$W"; mkdir -p "$W/src" "$W/payload"
c() { echo "/stageb/${1#"$S"/}"; }

stage() {  # stage <module dir> <name>
  local st=$W/src/$2
  mkdir -p "$st"
  cp -a "$1/." "$st/"
  rm -rf "$st/test" "$st/patches"
  cp -a "$DRV/include" "$st/include"
  cp "$DRV/psl_compat.h" "$st/"
  if [ "$TARGET" = stock ]; then
    printf 'PSL_TARGET := stock\nccflags-y += -DCONFIG_PSL_STOCK_GKI=1\n' > "$st/psl_target.mk"
  else
    printf 'PSL_TARGET := mainline\n' > "$st/psl_target.mk"
  fi
}

build() {  # build <name> [extra symvers]
  local st=$W/src/$1 out=$W/$1
  if [ "$TARGET" = stock ]; then
    local ea=(); [ -n "${2:-}" ] && ea=(--extra-symbols "$2")
    "$S/stock/modbuild/build-ext-module.sh" ${ea[@]+"${ea[@]}"} "$st" "$out" > "$W/$1.build.log" 2>&1 ||
      { tail -n 30 "$W/$1.build.log"; die "build of $1 failed"; }
    grep -E 'RESULT|FAIL' "$W/$1.build.log" | sed "s/^/  $1: /"
  else
    local ma=(W=1 C=1); [ -n "${2:-}" ] && ma+=("KBUILD_EXTRA_SYMBOLS=$(c "$2")")
    WERROR=1 KMI_STRICT=1 "$S/kernel/build-ext-module.sh" "$st" "$out" "$VARIANT" "${ma[@]}" \
      > "$W/$1.build.log" 2>&1 || { tail -n 30 "$W/$1.build.log"; die "build of $1 failed"; }
    grep -E 'kmi: .*\.ko|extmod: [0-9]+ warning' "$W/$1.build.log" | sed "s/^/  $1: /"
  fi
  [ -f "$out/$1.ko" ] || die "no $out/$1.ko"
}

log "run-fake: building the TEST modules for $TARGET/$VARIANT in $W"
stage "$HERE/fake" psl_vvfake
build psl_vvfake
stage "$DRV/psl_vivian_virtio" psl_vivian_virtio
build psl_vivian_virtio "$W/psl_vvfake/Module.symvers"

drun --name "psl-stageb-drvvirtio-echo-$$" -- \
  gcc -static -O2 -Wall -Wextra -Werror -o "$(c "$W/payload/rpmsg_echo")" \
  /stageb/drivers/psl_vivian_virtio/test/rpmsg_echo.c

cp "$HERE/payload-fake/run.sh" "$W/payload/run.sh"
chmod +x "$W/payload/run.sh"
cp "$W/psl_vivian_virtio/psl_vivian_virtio.ko" "$W/payload/"
if [ "$TARGET" = stock ]; then
  cp "$PSL_FS_DIR/system_dlkm/lib/modules/virtio_rpmsg_bus.ko" "$W/payload/"
  NS=/fwfs/system_dlkm/lib/modules/rpmsg_ns.ko
else
  vd=mainline; [ "$VARIANT" = debug ] && vd=mainline-debug
  vrb=$OUT_DIR/drivers/$vd/psl_virtio_rpmsg_bus/psl_virtio_rpmsg_bus.ko
  [ -f "$vrb" ] || die "missing $vrb: run drivers/build.sh mainline psl_virtio_rpmsg_bus (DEBUG=1 for debug)"
  cp "$vrb" "$W/payload/"
  NS=$(c "$OUT_DIR/kernel/$VARIANT/modules/rpmsg_ns.ko")
fi
{
  echo "# run-fake.sh $TARGET/$VARIANT: bus driver loaded later by the payload"
  echo "$NS"
  c "$W/psl_vvfake/psl_vvfake.ko"
  c "$W/psl_vivian_virtio/psl_vivian_virtio.ko"
} > "$W/modules.list"
sed 's/^/  modules: /' "$W/modules.list"

runner=$S/stock/bringup/run-$TARGET.sh
ra=(--icount --no-device --modules "$W/modules.list" --payload "$W/payload"
    --log "p1-drv-virtio-$NAME" --workdir "$W/run" --transcript none
    --expect 'VVTEST-RESULT: PASS')
[ "$TARGET" = mainline ] && ra+=(--variant "$VARIANT")
log "run-fake: $runner ${ra[*]} $*"
rc=0
"$runner" "${ra[@]}" "$@" || rc=$?
L=$LOG_DIR/p1-drv-virtio-$NAME.log
grep -aE 'VVTEST(-RESULT)?: ' "$L" | grep -avE 'VVTEST: PASS' | head -40 || true
grep -a 'VVTEST-RESULT' "$L" || echo "no VVTEST-RESULT line (rc $rc)"
exit "$rc"
