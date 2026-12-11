#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
#
# run-boot.sh - B7 end to end: vivian-ep starts in its fake boot stage (boot-stage=on), the
# clean-room stack with psl_vivian_boot serves the loader's image requests from a synthetic
# image set, the endpoint verifies what arrived and hands over to the running system, and the
# unchanged P3 "cli" payload then runs on the stack that came up.
#
#   drivers/test/b7/run-boot.sh b|c|bd|bm|bf ...   run the named configurations
#   drivers/test/b7/run-boot.sh compare         compare the results that exist
#   drivers/test/b7/run-boot.sh all             b c (REP 1 and 2 each), bd, bm, bf, compare
#
#   b   mainline 6.12.58-stageb + out/drivers/mainline/base/modules-boot.list, slot a,
#       autoboot (the request is replayed to the driver as an early message)
#   c   stock GKI + out/drivers/stock/modules-boot.list, otherwise as b
#   bd  as b on the debug kernel (KASAN, lockdep, DMA-API debug, kmemleak)
#   bm  as b with autoboot=0: slot b and the command line are set through sysfs, then "boot"
#       is written (explicit trigger; slot b has a zero-length image 3)
#   bf  as b, then a second boot with the stack up: the loader is restarted through sim_ctl
#       with a script of requests the driver must refuse or ignore (image 6, unknown command,
#       command 4, status 2) around a repeated image; the driver opens the session itself
#
# What a run does: generate the image set (userspace/boot-tools/mk-part-info.py), compose the
# payload (out/p3/a/payload/cli-ref + fw/vivian/*.img + payload/run.sh of this directory),
# derive the module list (dw-edma, glue and boot driver right after psl_liteipc, so the boot
# is served before the rest of the stack waits for the handshake), boot through
# drivers/test/p3/run-b.sh / run-c.sh with firmware_class.path=/payload/fw and the device
# properties boot-stage=on,bl-manifest=<set>,hdma-delay-us=1000, then check-boot.py.
#
# Environment: REP (1; 2 -> .../rerun, log suffix -rep2), QEMU_VOLUME (psl-stageb-qemu),
#              TIMEOUT (900; bd 2400), SEG_MAX (0x10000: several DMA segments per image)
# Output: out/b7/<cfg>/cli[/rerun]/ (run directory of run-b.sh / run-c.sh + b7-check.txt +
#         b7boot.txt + boot-events.txt), out/b7/e2e-compare.txt, logs/b7-<cfg>-cli[...].log,
#         logs/b7-e2e-compare.log
# Needs: BOOT=1 HDMA=1 drivers/build.sh mainline|stock psl_dw_edma (DEBUG=1 for bd) and a
#        QEMU volume whose model has the boot stage.
# Exit: 0 = every run passed its checks (and compare found no difference), 1 otherwise.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
S="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=../../../env.sh
source "$S/env.sh"

main() {

REP=${REP:-1} QVOL=${QEMU_VOLUME:-psl-stageb-qemu} SEG_MAX=${SEG_MAX:-0x10000}
B7=$OUT_DIR/b7
PREF=$OUT_DIR/p3/a/payload

# second boot of configuration bf: 9 items, 5 of them download requests the driver takes
FAULT_SCRIPT='6@0x1000,x9,x4,3@0x240000000,3@0x240000000+b3,s2,4@0x250000000+c,5@0x260000000,s1'

run_cfg() {  # b|c|bd|bm|bf
  local cfg=$1 tmo=${TIMEOUT:-900} ml slot=a mode=auto ref rc=0 d w params runner=()
  case "$cfg" in
    b|bm|bf) ml=$OUT_DIR/drivers/mainline/base/modules-boot.list; ref=$OUT_DIR/p3/b/cli/cli.txt ;;
    bd)   ml=$OUT_DIR/drivers/mainline/debug/modules-boot.list; ref=$OUT_DIR/p3/b/cli/cli.txt
          tmo=${TIMEOUT:-2400} ;;
    c)    ml=$OUT_DIR/drivers/stock/modules-boot.list; ref=$OUT_DIR/p3/c/cli/cli.txt ;;
    *)    die "unknown configuration $cfg" ;;
  esac
  [ "$cfg" != bm ] || { slot=b; mode=manual; }
  [ -f "$ml" ] || die "$ml missing (BOOT=1 HDMA=1 drivers/build.sh ...)"
  [ -f "$PREF/cli-ref/run.sh" ] || die "$PREF/cli-ref missing (frozen P3 payload)"
  [ -f "$ref" ] || die "$ref missing (reference cli run without a boot stage)"
  d=$B7/$cfg/cli; [ "$REP" = 1 ] || d=$d/rerun
  w=$B7/$cfg/work-r$REP
  rm -rf "$w"; mkdir -p "$w/proot/cli-ref"

  # 1. synthetic image set (deterministic) and its manifest
  python3 "$S/userspace/boot-tools/mk-part-info.py" --out "$w/set" --check > "$w/gen.txt"
  local cmdline manifest
  cmdline=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["cmdline"])' "$w/set/manifest.json")
  manifest=$(tr ',' '/' < "$w/set/boot-manifest-$slot.txt")

  # 2. payload: the P3 cli payload, the firmware files, the boot wrapper
  cp -a "$PREF/cli-ref/." "$w/proot/cli-ref/"
  mv "$w/proot/cli-ref/run.sh" "$w/proot/cli-ref/run-cli.sh"
  cp "$HERE/payload/run.sh" "$w/proot/cli-ref/run.sh"
  mkdir -p "$w/proot/cli-ref/fw"
  cp -a "$w/set/fw/vivian" "$w/proot/cli-ref/fw/"
  {
    echo "MODE=$mode"
    echo "SLOT=$slot"
    echo "CMDLINE='$cmdline'"
    echo "WAIT=120"
    if [ "$cfg" = bf ]; then
      echo "FAULTS=1"
      echo "FAULT_SCRIPT='$FAULT_SCRIPT'"
      echo "FAULT_REQUESTS=8"     # 3 of the first boot + image 6, 3, 3, 4, 5
      echo "FAULT_ITEMS=9"
    fi
  } > "$w/proot/cli-ref/b7-params"

  # 3. module list: boot path right after psl_liteipc, no test client
  params="seg_max=$SEG_MAX"
  if [ "$mode" = manual ]; then params+=" autoboot=0"; else params+=" cmdline_append=\"$cmdline\""; fi
  awk -v params="$params" '
    /^[[:space:]]*(#|$)/ { next }
    /psl_dw_edma\.ko|psl_vivian_hdma\.ko/ { early[++n] = $0; next }
    /psl_vivian_boot\.ko/ { early[++n] = $0 " " params; next }
    /psl_hdma_test\.ko/ { next }
    { rest[++m] = $0 }
    END {
      for (i = 1; i <= m; i++) {
        print rest[i]
        if (rest[i] ~ /psl_liteipc\.ko/) for (j = 1; j <= n; j++) print early[j]
      }
    }' "$ml" > "$w/modules.list"
  [ "$(grep -c 'psl_vivian_boot\.ko' "$w/modules.list")" = 1 ] || die "$ml has no psl_vivian_boot.ko"

  # 4. boot
  local props="boot-stage=on,bl-manifest=$manifest,hdma-delay-us=1000"
  local append="firmware_class.path=/payload/fw"
  local lp=b7-$cfg
  log "b7 e2e: configuration $cfg rep $REP -> ${d#"$S"/}"
  set +e
  case "$cfg" in
    b|bm|bd|bf)
      runner=(--out "$d" --rep "$REP" --log-prefix "$lp" --qemu-volume "$QVOL" --timeout "$tmo"
              --modules "$w/modules.list" --payload-root "$w/proot" --append "$append"
              --device-props "$props")
      [ "$cfg" != bd ] || runner+=(--variant debug)
      (cd "$S" && bash drivers/test/p3/run-b.sh "${runner[@]}" cli) > "$w/runner.txt" 2>&1 ;;
    c)
      (cd "$S" && bash drivers/test/p3/run-c.sh --out-root "$B7/c" --rep "$REP" --log-prefix "$lp" \
         --qemu-volume "$QVOL" --timeout "$tmo" --modules "$w/modules.list" \
         --payload-root "$w/proot" --append "$append" --device-props "$props" cli) > "$w/runner.txt" 2>&1 ;;
  esac
  rc=$?
  set -e
  [ -d "$d" ] || { cat "$w/runner.txt" >&2; die "no run directory $d"; }
  cp "$w/runner.txt" "$d/runner.txt"
  cp "$w/set/manifest.json" "$d/manifest.json"
  cp "$w/modules.list" "$d/modules-b7.list"

  # 5. verdict
  if [ -f "$d/serial.log" ]; then
    sed -n '/^-----BEGIN PSL UT B7BOOT-----$/,/^-----END PSL UT B7BOOT-----$/p' "$d/serial.log" | sed '1d;$d' > "$d/b7boot.txt"
  fi
  [ ! -f "$d/cli.transcript" ] || grep -a -E '^[0-9]+ [SDX] (boot|hdma|hs) |^[0-9]+ S rsc a55 ' "$d/cli.transcript" > "$d/boot-events.txt" || true
  local crc=0
  [ "$cfg" != bf ] || mode=faults
  python3 "$HERE/check-boot.py" "$d" "$d/manifest.json" "$slot" "$mode" "$ref" >&2 || crc=$?
  echo "runner exit $rc, check exit $crc" >> "$d/b7-check.txt"
  # the work directory holds the initramfs inputs (stock modules for c): never keep it
  find "$w" -depth -delete
  [ "$rc" = 0 ] && [ "$crc" = 0 ]
}

compare() {
  local out=$B7/e2e-compare.txt bad=0 x y f pair
  {
    echo "# b7 e2e: comparison of the runs that exist ($(date -u +%FT%TZ))"
    for x in "$B7"/*/cli "$B7"/*/cli/rerun; do
      [ -f "$x/b7-check.txt" ] || continue
      echo "${x#"$B7"/}: $(grep '^b7-check' "$x/b7-check.txt") ($(tail -n 1 "$x/b7-check.txt"))"
      grep -q '^b7-check .* PASS$' "$x/b7-check.txt" && grep -q 'runner exit 0, check exit 0' "$x/b7-check.txt" || bad=1
    done
    # stable guest view of the boot: identical between configurations of the same slot / mode
    for pair in "b/cli c/cli" "b/cli bd/cli" "b/cli b/cli/rerun" "c/cli c/cli/rerun"; do
      x=${pair% *}; y=${pair#* }
      [ -s "$B7/$x/b7boot.txt" ] && [ -s "$B7/$y/b7boot.txt" ] || { case "$pair" in "b/cli c/cli") echo "b7boot $x vs $y: MISSING"; bad=1 ;; esac; continue; }
      # the command line starts with the device tree's /chosen/copro_bootargs, which only the
      # DTB of configuration c has: left out when two configurations are compared
      f='^cmdline'; case "$pair" in *rerun) f='^$' ;; esac
      if diff -u <(grep -v "$f" "$B7/$x/b7boot.txt") <(grep -v "$f" "$B7/$y/b7boot.txt") > "$B7/e2e-diff.tmp"; then echo "b7boot $x vs $y: IDENTICAL"
      else echo "b7boot $x vs $y: DIFFERENT"; cat "$B7/e2e-diff.tmp"; bad=1; fi
    done
    # the model's view (boot-img lines: length, CRC, verdict; without the command line fields)
    for pair in "b/cli c/cli" "b/cli bd/cli"; do
      x=${pair% *}; y=${pair#* }
      [ -s "$B7/$x/boot-events.txt" ] && [ -s "$B7/$y/boot-events.txt" ] || continue
      if diff <(grep -a ' boot-img ' "$B7/$x/boot-events.txt" | cut -d' ' -f2- | sed -E 's/ cl_(len|crc)=[^ ]*//g') \
              <(grep -a ' boot-img ' "$B7/$y/boot-events.txt" | cut -d' ' -f2- | sed -E 's/ cl_(len|crc)=[^ ]*//g') > "$B7/e2e-diff.tmp"; then
        echo "boot-img lines $x vs $y: IDENTICAL"
      else echo "boot-img lines $x vs $y: DIFFERENT"; cat "$B7/e2e-diff.tmp"; bad=1; fi
    done
    # determinism: whole device transcript and cli output of a repetition
    for x in b c; do
      [ -s "$B7/$x/cli/cli.transcript" ] && [ -s "$B7/$x/cli/rerun/cli.transcript" ] || continue
      for f in cli.transcript cli.txt; do
        if cmp -s "$B7/$x/cli/$f" "$B7/$x/cli/rerun/$f"; then echo "determinism $x $f: IDENTICAL (sha256 $(shasum -a 256 "$B7/$x/cli/$f" | cut -c1-16))"
        else echo "determinism $x $f: DIFFERENT"; bad=1; fi
      done
    done
    rm -f "$B7/e2e-diff.tmp"
    echo "COMPARE: $([ "$bad" = 0 ] && echo PASS || echo FAIL)"
  } > "$out"
  cp "$out" "$LOG_DIR/b7-e2e-compare.log"
  cat "$out" >&2
  return "$bad"
}

[ $# -ge 1 ] || { sed -n '3,/^set -euo/{/^set -euo/!p;}' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
mkdir -p "$B7"
fail=0
for a in "$@"; do
  case "$a" in
    all) for c in b c; do REP=1 run_cfg "$c" || fail=1; REP=2 run_cfg "$c" || fail=1; done
         REP=1 run_cfg bd || fail=1; REP=1 run_cfg bm || fail=1; REP=1 run_cfg bf || fail=1
         compare || fail=1 ;;
    compare) compare || fail=1 ;;
    b|c|bd|bm|bf) run_cfg "$a" || fail=1 ;;
    -h|--help) sed -n '3,/^set -euo/{/^set -euo/!p;}' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown argument $a" ;;
  esac
done
exit "$fail"
}

main "$@"
